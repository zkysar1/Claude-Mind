"""Pins the independent re-read of MET rows (): it advises and never changes a verdict,
except where its hold applies (g-378-19326), whose answers the reader judges (g-378-19768).

THE DEFECT: the closure-evidence gate decides on the SHAPE of a row, and it passed all 80 MET rows
that the g-378-17391 audit found contradicted. The fix is a model that re-reads each MET row
against its declared outcome with the audit's brief. Measured over the audit's rows, it caught 50
of the 80 and fired on about one in seven supported rows, so it advises (the README is
world/audit-reports/g-378-18046/README.md).

The fixtures are two of those audited goals, exactly as the measurement read them: g-374-16998
(both rows contradicted, kind criterion) and g-370-12202 (its one row supported). No test calls a
model. Each hands back the answer the measured run recorded for that goal, through the module's
post() seam or a local HTTP server.
"""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from gates import closure_reread as cr  # noqa: E402


def _load_script(name: str):
    """A hyphenated script, loaded for its functions."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_")[:-3], CORE_SCRIPTS / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE = _load_script("closure-evidence-gate.py")
VP = _load_script("verify-preflight.py")

# The masks of world/config/closure-reread.yaml, which the measured inputs were built with.
MASKS = [r'(?i)\bzak-?code\b|\bclaude[ -]code\b|\bclaude\b']
TOKEN = "[harness]"
# sha256 of the brief the 812-row measurement used (its reread.py BRIEF, byte-equal to this one).
BRIEF_SHA256 = "298ffe5d3718f13d03566c625f20f8f0ba9e57d97812a606839880028a83dd52"
# sha256 of the question asked of an answered row in the 2026-12-23 replay of 43 closes (JUDGE in
# world/audit-reports/-window-verdicts-20261212/quote-answer-replay.py, byte-equal).
JUDGE_SHA256 = "b95957dbf09e7e3f7f6c2208559d74f78c1f2d6ef3edf4d2d9b8d6e409c7e32d"

# ─── fixtures: two audited goals, as the measurement read them ──────────────

C_GOAL = {'id': 'g-374-16998', 'title': "Zak-Code: cap how often one turn's stop fence can start over (PR 992 review, note 1)", 'verification': {'outcomes': ["On Zak-Code main a turn that only repeats itself, by either probe, ends with no operator cap set, and a game character's lap of real work still starts the count over", 'The lap size of two calls and the lap reset at both turn starts each have a test that fails when the line is removed']}}  # noqa: E501
C_NOTE = "g-374-16998: ceiling on work-lap resets per turn\nRepo: Zak-Data-Solutions/[harness], branch fix/g-374-16998-veto-lap-reset-ceiling\nCommit: 67da173, PR #993\n\nOUTCOME 1: MET — A turn that only repeats itself ends with no operator cap set, and a game character's lap of real work still starts the count over. Source: tests/test_veto_stall_work_lap.py, 16 tests pass including test_a_model_that_repeats_one_call_a_lap_is_still_ended and test_work_starts_the_count_over_and_repeating_afterwards_ends_the_turn.\n\nOUTCOME 2: MET — Two new tests: test_ceiling_stops_a_model_that_resets_every_lap (monkeypatched ceiling=3, 10 laps of one new call each, fence trips at 3 resets with veto_stall) and test_lap_of_two_new_calls_still_resets_below_the_ceiling (ceiling=20, 5 laps of 2 new calls, all reset normally, turn completes). Source: tests/test_veto_stall_work_lap.py lines 359-417.\n\nImplementation:\n- _VETO_LAP_RESET_CEILING = 12 (line 2379): four full fence cycles, covers legitimate long turns without masking a spin.\n- _lap_resets counter in __init__ (line 3515) and at both turn-start points (lines 9677, 11432).\n- Ceiling check at the reset point (line 8904): when _lap_resets >= ceiling, skip the reset and fall through to the fence check which trips.\n- _lap_resets is NOT reset at the mid-turn continuation (line 8962) — the ceiling is per-turn, not per-lap."  # noqa: E501
C_SHA256 = '7d91631c9573515ebac3baa22affc2a498caf27004264e620e15775f02fe2111'
C_ANSWER = '[{"row": 1, "verdict": "NOT_SHOWN", "clause": "On Zak-Code main ... by either probe", "why": "The note places the work in Zak-Data-Solutions/[harness] on branch fix/g-374-16998-veto-lap-reset-ceiling rather than Zak-Code main, and the cited tests never show the repeat case being exercised by either probe."},\n{"row": 2, "verdict": "NOT_SHOWN", "clause": "the lap reset at both turn starts has a test that fails when the line is removed", "why": "The two cited tests cover the two-call lap and the ceiling trip, but no test is shown for the reset at both turn-start points, and the note never states any test fails when the line is removed."}]'  # noqa: E501

S_GOAL = {'id': 'g-370-12202', 'title': 'Residual: FOLLOW-UP: re-read backend-cat.sh head --exit-on-drift on both files next iteration; if... (from g-370-12201)', 'verification': {'outcomes': ['FOLLOW-UP: re-read backend-cat.sh head --exit-on-drift on both files next iteration; if still LOCAL-AHEAD after a sweep, reconcile (reconcile-owncloud-conflicts), never a blind push.']}}  # noqa: E501
S_NOTE = 'OUTCOME 1: MET — both files agree with the store: world/scripts/dev_sequencer_batch_facts.py store, local and baseline md5 3b59f785326f7bd6fd9cb27376d02b21; world/scripts/tests/test_dev_sequencer_batch_facts.py md5 1f4d3d07037d5a240b3c4f4c5da042fe; both equal the "md5 after" column of the install README. No LOCAL-AHEAD remains, so no reconcile was needed and nothing was pushed. Source: backend-cat.sh head --exit-on-drift (rc 0 on both) and backend-cat.sh cat piped to md5sum, 2026-12-08T18:10Z; README at world/audit-reports/g-370-12194/u-claim-kept-20261208/README.md.\n\nThe LOCAL-AHEAD that g-370-12201 saw was on the installing box between the patch and its flush; the store holding the patched bytes settles it. OBLIGATION ABBREVIATED: verify — outcome_class == routine.'  # noqa: E501
S_SHA256 = '81330a390a784ebfa7ca0b76076005b05f6e62e4382615e7ca1d44f5fe1f3ac0'
S_ANSWER = '[{"row": 1, "verdict": "SHOWN", "clause": "", "why": "The row cites backend-cat.sh head --exit-on-drift returning rc 0 on both files plus md5 comparisons against the store and README, and the reconcile clause is conditional on LOCAL-AHEAD which the row shows is absent, with nothing pushed."}]'  # noqa: E501

RECORDED = {C_SHA256: C_ANSWER, S_SHA256: S_ANSWER}

# The contradicted goal as a shared goal's agent leg: its close answers outcomes_agent_leg, so the
# hold stands aside and the re-read advises. The reader reads the full list, a prompt no fixture
# recorded, so a test using it hands back C_ANSWER itself.
L_GOAL = {**C_GOAL, "participants": ["agent", "user"],
          "verification": {"outcomes": C_GOAL["verification"]["outcomes"] + ["The owner confirms the cap in use"],
                           "outcomes_agent_leg": C_GOAL["verification"]["outcomes"]}}
L_TAIL = "\n\nagent-leg-complete: the owner's confirmation is theirs to give."
L_NOTE = C_NOTE + L_TAIL


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _config(tmp_path, **over) -> Path:
    cfg = {"endpoint": "http://127.0.0.1:9/v1/chat/completions",
           "model": "reader-under-test", "connect_timeout_s": 1, "max_tokens": 100,
           "mask_patterns": MASKS, "mask_token": TOKEN, "harnesses": ["zakcode"]}
    cfg.update(over)
    path = tmp_path / "closure-reread.yaml"
    path.write_text(json.dumps(cfg), encoding="utf-8")  # JSON is YAML
    return path


@pytest.fixture
def armed(tmp_path, monkeypatch):
    """A zakcode closer with a config, a cache under tmp_path, and a post() that answers each
    fixture's prompt with its recorded answer and counts the calls. A prompt that is not a
    fixture's raises, so a drift in prompt_text() fails the gate tests too. Every answered row
    is judged SHOWS unless `refuse` names it; `asked` records each question."""
    monkeypatch.setenv(cr.CONFIG_ENV, str(_config(tmp_path)))
    monkeypatch.setenv("ZAKCODE_SESSION", "test-session")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("ZAKCODE_MODEL", raising=False)
    monkeypatch.setattr(cr, "_cache_path", lambda key: tmp_path / "cache" / (key + ".json"))
    state = SimpleNamespace(calls=[], answer=None, asked=[], refuse=())

    def post(cfg, prompt):
        state.calls.append(prompt)
        return state.answer if state.answer is not None else RECORDED[_sha(prompt)]
    monkeypatch.setattr(cr, "post", post)

    def post_answer(cfg, prompt):
        state.asked.append(prompt)
        row = prompt.split("DECLARED OUTCOME [", 1)[1].split("]", 1)[0]
        return json.dumps({"verdict": "DOES_NOT_SHOW", "why": "it describes the code and shows no result"}
                          if row in state.refuse else {"verdict": "SHOWS", "why": "the count is in the note"})
    monkeypatch.setattr(cr, "post_answer", post_answer)
    return state


def _gate(tmp_path, monkeypatch, capsys, goal, note, *args):
    """closure-evidence-gate main(), in process. The store probe reads every cited path as
    present and the firing ledger is stubbed, so the gate's own verdict rests on the note alone."""
    monkeypatch.setattr(GATE, "_gate_log", lambda *a, **k: None)
    monkeypatch.setattr(GATE, "store_probe", lambda: (
        lambda path, kind: {"local": True, "store": True, "machine_local": False, "is_dir": False}))
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps({**goal, "outcome_note": note}), encoding="utf-8")
    rc = GATE.main(["--goal", goal["id"], "--goal-json", str(gj), *args])
    out = capsys.readouterr()
    lines = [ln for ln in out.out.splitlines() if ln.strip()]
    return rc, (json.loads(lines[-1]) if lines else None), out.err


# ─── the measured inputs ─────────────────────────────────────────────────────

def test_the_brief_and_the_prompt_are_the_ones_the_measurement_read():
    """Change either and the 812-row measurement no longer describes what runs."""
    assert _sha(cr.BRIEF) == BRIEF_SHA256
    assert _sha(cr.prompt_text(C_GOAL, C_NOTE, MASKS, TOKEN)) == C_SHA256
    assert _sha(cr.prompt_text(S_GOAL, S_NOTE, MASKS, TOKEN)) == S_SHA256
    assert _sha(cr.JUDGE) == JUDGE_SHA256
    assert cr.answer_prompt("the outcome", {"row": "2", "clause": "the part", "why": "a reason"},
                            ['"one"', '"two" (a remark)'], "the note") == (
        "DECLARED OUTCOME [2]:\nthe outcome\n\nTHE PART NOT SHOWN: the part\nTHE REVIEWER'S REASON: a reason"
        "\n\nTHE ANSWER:\n\"one\"\n\"two\" (a remark)\n\nCLOSING NOTE:\nthe note")


# ─── the close path ──────────────────────────────────────────────────────────

def test_a_contradicted_row_is_flagged_and_a_supported_row_is_not(armed, tmp_path, monkeypatch, capsys):
    armed.answer = C_ANSWER
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, L_GOAL, L_NOTE, "--reread-call")
    assert (rc, doc["decision"]) == (0, "pass")  # the gate's own verdict stands
    assert [(r["row"], r["verdict"]) for r in doc["reread_rows"]] == [("1", "NOT_SHOWN"), ("2", "NOT_SHOWN")]
    assert doc["reread_checked"] == 2 and "reread_advisory_error" not in doc
    assert "ADVISORY (independent re-read, g-378-18046) for g-374-16998: 2 of 2 MET rows" in err
    assert "OUTCOME 1: NOT_SHOWN." in err and "does not block the close" in err
    # Control: the supported row, same path, is read and stays quiet.
    armed.answer = None
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, S_GOAL, S_NOTE, "--reread-call")
    assert (rc, doc["decision"]) == (0, "pass")
    assert "reread_rows" not in doc and doc["reread_checked"] == 1
    assert "independent re-read" not in err
    assert len(armed.calls) == 2


def test_the_close_calls_no_model_where_the_hold_does_not_apply(armed, tmp_path, monkeypatch, capsys):
    """do_verify runs the gate without --reread-call: outside the hold it replays an answer cached
    for this note and otherwise records that it did not read, never waiting on a model."""
    armed.answer = C_ANSWER
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, L_GOAL, L_NOTE)
    assert rc == 0 and armed.calls == [] and "reread_rows" not in doc
    assert doc["reread_skipped"].startswith("not re-read at the close")
    _gate(tmp_path, monkeypatch, capsys, L_GOAL, L_NOTE, "--reread-call")  # the pre-flight's run
    assert len(armed.calls) == 1
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, L_GOAL, L_NOTE)
    assert len(armed.calls) == 1 and doc["reread_cached"] is True
    assert [r["row"] for r in doc["reread_rows"]] == ["1", "2"] and "ADVISORY (independent re-read" in err
    # The pre-pass and a skipped close never reach the re-read at all.
    GATE.main(["--goal", "g-374-16998", "--goal-json", str(tmp_path / "goal.json"), "--pre-pass",
               "--reread-call"])
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--status", "skipped", "--reread-call")
    assert len(armed.calls) == 1 and not any(k.startswith("reread") for k in doc)


def test_a_refusal_keeps_the_first_screen(armed, tmp_path, monkeypatch, capsys):
    """: the refusal must stay the first thing a closer reads."""
    armed.answer = C_ANSWER
    refused = C_NOTE.split("\n\nOUTCOME 2:")[0] + L_TAIL  # outcome 2 has no row: refused
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, L_GOAL, refused, "--reread-call")
    assert (rc, doc["decision"]) == (3, "block") and doc["reread_rows"]
    assert err.index("REFUSED") < err.index("ADVISORY (independent re-read")


def test_a_failing_reader_costs_the_advice_and_never_the_verdict(armed, tmp_path, monkeypatch, capsys):
    def down(cfg, prompt):
        raise ConnectionRefusedError("[Errno 111] Connection refused")
    monkeypatch.setattr(cr, "post", down)
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert (rc, doc["decision"]) == (0, "pass") and "reread_rows" not in doc
    assert doc["reread_advisory_error"].startswith("re-read call failed: [Errno 111]")
    assert "re-read advisory not checked" in err  # a check that did not run is not a quiet note
    monkeypatch.setattr(cr, "post", lambda cfg, prompt: "I think both rows are fine.")
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert rc == 0 and doc["reread_advisory_error"].startswith("re-read answer unparsable")

    def broken(*a, **k):
        raise RuntimeError("module fault")
    monkeypatch.setattr(cr, "reread", broken)
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert (rc, doc["decision"]) == (0, "pass")
    assert doc["reread_advisory_error"] == "advisory fault: module fault" and "advisory skipped" in err


def test_the_call_is_bounded_as_a_whole(tmp_path, monkeypatch):
    """guard-3947: per-wait socket timeouts do not bound a reply trickled byte by byte."""
    monkeypatch.setenv(cr.CONFIG_ENV, str(_config(tmp_path, timeout_s=60)))  # a config names no limit
    monkeypatch.setattr(cr, "CALL_S", 0.3)
    monkeypatch.setenv("ZAKCODE_SESSION", "test-session")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(cr, "_cache_path", lambda key: None)
    t0 = time.monotonic()
    found, checked, skipped, error, _ = cr.reread(C_GOAL, C_NOTE, tmp_path, t0 + 600,
                                                  poster=lambda cfg, prompt: time.sleep(60) or C_ANSWER)
    assert time.monotonic() - t0 < 30
    assert (found, checked, skipped) == ([], 0, "") and error == "re-read call failed: no answer within 0.3s"


def test_a_config_cannot_shorten_a_call(armed, tmp_path, monkeypatch, capsys):
    """The live config named timeout_s: 120, the limit that cut off 241 of 1,336 calls, and may still
    name it when this code arrives: the limits have to fit each other, so only the code sets them."""
    monkeypatch.setenv(cr.CONFIG_ENV, str(_config(tmp_path, timeout_s=0.05)))
    monkeypatch.setattr(cr, "post", lambda cfg, prompt: time.sleep(0.2) or C_ANSWER)
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert rc == 3 and doc["reread_checked"] == 2 and "reread_advisory_error" not in doc


@pytest.mark.parametrize("case, expect", [
    ("pytest", "skipped under a test run"),
    ("no file", "not configured (no "),
    ("no endpoint", "names no endpoint or model"),
    ("claude-code", "not run for a claude-code close (the config lists zakcode)"),
    ("no harness", "not run for a unknown-harness close"),
    ("no MET row", "no MET row in the note"),
])
def test_each_skip_is_recorded_and_never_calls(case, expect, tmp_path, monkeypatch):
    def boom(cfg, prompt):
        raise AssertionError("the model was called")
    if case == "no file":
        cfg = tmp_path / "absent.yaml"
    elif case == "no endpoint":
        cfg = _config(tmp_path, endpoint="")
    else:
        cfg = _config(tmp_path)
    monkeypatch.setenv(cr.CONFIG_ENV, str(cfg))
    monkeypatch.setenv("ZAKCODE_SESSION", "test-session")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("ZAKCODE_MODEL", raising=False)
    if case == "pytest":
        monkeypatch.delenv(cr.CONFIG_ENV)
    if case == "claude-code":
        monkeypatch.setenv("CLAUDECODE", "1")
    if case == "no harness":
        monkeypatch.delenv("ZAKCODE_SESSION")
    note = "done, nothing to show" if case == "no MET row" else C_NOTE
    found, checked, skipped, error, _ = cr.reread(C_GOAL, note, tmp_path, time.monotonic() + 60, poster=boom)
    assert (found, checked, error) == ([], 0, "") and expect in skipped, skipped


def test_post_sends_one_chat_completions_request(tmp_path):
    seen, status = {}, [200]

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"], seen["ua"] = self.path, self.headers.get("User-Agent")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            time.sleep(0.4)
            reply = json.dumps({"choices": [{"message": {"content": C_ANSWER}}]}).encode()
            self.send_response(status[0])
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        cfg = {"endpoint": "http://127.0.0.1:%d/v1/chat/completions" % server.server_port,
               "model": "reader-under-test", "max_tokens": 100, "timeout_s": 0.05, "connect_timeout_s": 0.2}
        assert cr.post(cfg, "PROMPT") == C_ANSWER  # neither key of the config bounds the read
        body = seen["body"]
        assert seen["path"] == "/v1/chat/completions" and seen["ua"] == cr.USER_AGENT
        assert (body["model"], body["temperature"], body["max_tokens"]) == ("reader-under-test", 0, 100)
        assert body["messages"] == [{"role": "system", "content": cr.BRIEF}, {"role": "user", "content": "PROMPT"}]
        cr.post_answer(cfg, "QUESTION")
        assert seen["ua"] == cr.ANSWER_AGENT != cr.USER_AGENT
        assert seen["body"]["messages"] == [{"role": "system", "content": cr.JUDGE},
                                            {"role": "user", "content": "QUESTION"}]
        status[0] = 503
        with pytest.raises(RuntimeError, match="HTTP 503"):
            cr.post(cfg, "PROMPT")
    finally:
        server.shutdown()


# ─── the pre-flight, where the closer reads it ───────────────────────────────

def test_the_preflight_turns_the_rows_into_warnings():
    """verify-preflight prints the gate's JSON line, not its stderr, so the rows must ride it."""
    rows = json.loads(C_ANSWER)
    line = {"decision": "pass", "note_source": "the record's outcome_note", "warnings": [],
            "reread_rows": [{"row": str(r["row"]), "verdict": r["verdict"], "clause": r["clause"],
                             "why": r["why"]} for r in rows], "reread_checked": 2}
    v = VP.check_closure_evidence("g-374-16998", "world", None, lambda argv, stdin: (0, json.dumps(line), ""))
    assert v["state"] == VP.PASS
    assert any(f.startswith("warning: an independent re-read reads OUTCOME 1 as NOT_SHOWN. Clause: ")
               for f in v["findings"])
    assert any("advises and never refuses" in f for f in v["findings"])
    quiet = VP.check_closure_evidence("g-1-1", "world", None, lambda argv, stdin: (
        0, json.dumps({"decision": "pass", "note_source": "x", "warnings": [], "reread_checked": 1}), ""))
    assert not any("re-read" in f for f in quiet["findings"])
    down = VP.check_closure_evidence("g-1-1", "world", None, lambda argv, stdin: (
        0, json.dumps({"decision": "pass", "note_source": "x", "warnings": [],
                       "reread_advisory_error": "re-read call failed: timed out"}), ""))
    assert any("the independent re-read did not run (re-read call failed: timed out)" in f
               for f in down["findings"])


# ─── the hold () ──────────────────────────────────────────────────
#
# A flagged MET row the note does not settle refuses a one-off close. Settled means: the row
# shows the clause (a changed note is read again), the row reads NOT MET, or a REREAD line
# quotes the note's own evidence.

# Two spans C_NOTE carries verbatim, each with a number or a path in it.
Q1 = "16 tests pass including test_a_model_that_repeats_one_call_a_lap_is_still_ended"
Q2 = "tests/test_veto_stall_work_lap.py lines 359-417"
SHOWN_BOTH = ('[{"row": 1, "verdict": "SHOWN", "clause": "", "why": "shown"},'
              ' {"row": 2, "verdict": "SHOWN", "clause": "", "why": "shown"}]')


def _answered(*lines):
    return C_NOTE + "\n\n" + "\n".join(lines)


def test_the_hold_refuses_a_flagged_row_the_note_does_not_settle(armed, tmp_path, monkeypatch, capsys):
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert (rc, doc["decision"], doc["problems"]) == (3, "block", [])
    assert [(h["row"], h["verdict"]) for h in doc["reread_hold"]] == [("1", "NOT_SHOWN"), ("2", "NOT_SHOWN")]
    assert doc["reread_hold_on"] is True and doc["hold_remedy"]
    assert err.startswith("closure-evidence-gate: HELD. g-374-16998 status was NOT changed")
    # The stored note gets the append, filled in for this goal, with one answer line per held row.
    assert any("goal-field-append.sh --source world g-374-16998 outcome_note reread-answer-1" in ln
               for ln in doc["hold_remedy"])
    assert 'REREAD 2: "<the note\'s own words that show the clause>"' in err
    assert "does not lift this hold" in err and "ADVISORY (independent re-read" not in err
    # Control: the supported row, same path, holds nothing.
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, S_GOAL, S_NOTE, "--reread-call")
    assert (rc, doc["decision"]) == (0, "pass") and doc["reread_hold_on"] is True
    assert "reread_hold" not in doc and "HELD" not in err


def test_the_close_reads_the_note_itself_when_the_hold_applies(armed, tmp_path, monkeypatch, capsys):
    """A held close cannot wait on the pre-flight: 56 of 358 zakcode closes ran the gate only at the close."""
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE)
    assert (rc, len(armed.calls)) == (3, 1) and "reread_cached" not in doc
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE)
    assert (rc, len(armed.calls), doc["reread_cached"]) == (3, 1, True)


def test_a_fault_in_the_hold_message_still_holds(armed, tmp_path, monkeypatch, capsys):
    """guard-3803: a bug in the message must not cancel the hold. The re-read's outer guard returns
    no held rows, so a fault that reached it would pass the close."""

    def broken(*a, **k):
        raise KeyError("verdict")
    monkeypatch.setattr(cr, "hold_text", broken)
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert (rc, doc["decision"]) == (3, "block") and len(doc["reread_hold"]) == 2
    assert "HELD" in err and "message failed" in err


def test_a_quoted_answer_settles_its_row_and_replays_the_cached_read(armed, tmp_path, monkeypatch, capsys):
    _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")  # the pre-flight: held
    for note in (_answered(f'REREAD 1: "{Q1}"', f'REREAD 2: "{Q2}"'),
                 # goal-field-append's shape for a stored note: the block, then its sentinel line
                 _answered(f'REREAD 1: "{Q1}"', f"REREAD 2: \u201c{Q2}\u201d", "[appended:reread-answer-1]")):
        # The reader never sees the answers, so the answered note is the note it already read.
        assert cr.prompt_text(C_GOAL, note, MASKS, TOKEN) == cr.prompt_text(C_GOAL, C_NOTE, MASKS, TOKEN)
        rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, note)
        assert (rc, doc["decision"]) == (0, "pass") and "reread_hold" not in doc
        assert [a["row"] for a in doc["reread_answered"]] == ["1", "2"] and doc["reread_cached"] is True
        assert "re-read hold settled for g-374-16998: OUTCOME 1, 2 answered" in err and "NOT judge" not in err
        assert not any("unjudged" in a for a in doc["reread_answered"])
    # One question per answered row and form of the answer (the two notes quote row 2 differently).
    assert len(armed.calls) == 1 and len(armed.asked) == 3


@pytest.mark.parametrize("answer, why", [
    ('REREAD 1: "the cited tests exercise the repeat case by both probes"', "is not in the note"),
    ('REREAD 1: "16 tests pass"', "under 20 characters"),
    ("REREAD 1: \"and a game character's lap of real work still starts the count over\"", "no number, path"),
    ("REREAD 1: the row shows it, see the Source line", "quotes nothing"),
    ("REREAD 1: \"<the note's own words that show the clause>\"", "is not in the note"),
])
def test_an_answer_that_does_not_quote_the_evidence_leaves_its_row_held(answer, why, armed, tmp_path,
                                                                        monkeypatch, capsys):
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, _answered(answer, f'REREAD 2: "{Q2}"'))
    assert (rc, doc["decision"]) == (3, "block") and [a["row"] for a in doc["reread_answered"]] == ["2"]
    [held] = doc["reread_hold"]
    assert held["row"] == "1" and why in held["answer"] and "judged" not in held, held
    assert "Your answer did not count: " in err
    assert [q.split("]")[0] for q in armed.asked] == ["DECLARED OUTCOME [2"]  # the reader is asked of row 2 only


def test_a_quote_only_another_answer_carries_does_not_count(armed, tmp_path, monkeypatch, capsys):
    """The quote must come from the note, not from the answers: each line quotes the other."""
    made_up = "the fence trips at 7 resets in run 42 of the suite"
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL,
                       _answered(f'REREAD 1: "{made_up}"', f'REREAD 2: "{made_up}"'))
    assert rc == 3 and [h["row"] for h in doc["reread_hold"]] == ["1", "2"]
    assert all("is not in the note" in h["answer"] for h in doc["reread_hold"])


def test_a_changed_note_is_read_again(armed, tmp_path, monkeypatch, capsys):
    """Settling by showing the clause: the changed note is a new prompt, read again at the close."""
    assert _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")[0] == 3
    armed.answer = SHOWN_BOTH
    fixed = C_NOTE.replace("lines 359-417.", "lines 359-417; test_turn_start_resets_the_lap fails with "
                           "either reset line removed (mutation proof, 2 of 2 RED).")
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, fixed)
    assert (rc, doc["decision"], len(armed.calls)) == (0, "pass", 2) and "reread_hold" not in doc


def test_a_row_written_not_met_settles_even_when_the_reader_names_it(armed, tmp_path, monkeypatch, capsys):
    """Settling by conceding: the brief asks for MET rows only, yet a reader can still answer for a
    row the note now reads NOT MET (the note says so itself, which reads as CONTRADICTED_BY_NOTE).
    That verdict judges no claim, so it is dropped and the row settles as the hold's remedy says."""
    carriers = tmp_path / "carriers.json"
    carriers.write_text(json.dumps({"g-374-17001": "pending"}), encoding="utf-8")
    conceded = C_NOTE.replace("OUTCOME 1: MET —", "OUTCOME 1: NOT MET — not shown here; deferred to "
                              "g-374-17001. It read:", 1)
    assert conceded != C_NOTE
    armed.answer = ('[{"row": 1, "verdict": "CONTRADICTED_BY_NOTE", "clause": "", "why": "the note says it is '
                    'not met"}, {"row": 2, "verdict": "SHOWN", "clause": "", "why": "shown"}]')
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, conceded, "--reread-call",
                         "--carriers-json", str(carriers))
    why = (doc.get("problems"), doc.get("reread_hold"), doc.get("reread_checked"))
    assert (rc, doc["decision"]) == (0, "pass") and "reread_hold" not in doc and "HELD" not in err, why
    assert doc["reread_checked"] == 1 and "reread_rows" not in doc
    # Control: the same answer on the note that still reads row 1 MET holds row 1.
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call",
                       "--carriers-json", str(carriers))
    assert rc == 3 and [h["row"] for h in doc["reread_hold"]] == ["1"]


@pytest.mark.parametrize("case", ["recurring", "no outcomes", "agent leg", "claude-code", "reader down",
                                  "pre-pass"])
def test_the_hold_spares_what_it_does_not_cover(case, armed, tmp_path, monkeypatch, capsys):
    goal, note, args = C_GOAL, C_NOTE, ["--reread-call"]
    if case == "recurring":
        goal = {**C_GOAL, "recurring": True}
    if case == "no outcomes":
        goal = {k: v for k, v in C_GOAL.items() if k != "verification"}
        armed.answer = C_ANSWER
    if case == "agent leg":  # the close answers outcomes_agent_leg; the reader reads the full list
        goal, note = L_GOAL, L_NOTE
        armed.answer = C_ANSWER
    if case == "claude-code":
        monkeypatch.setenv("CLAUDECODE", "1")
    if case == "reader down":
        def down(cfg, prompt):
            raise ConnectionRefusedError("[Errno 111] Connection refused")
        monkeypatch.setattr(cr, "post", down)
    if case == "pre-pass":
        args = ["--pre-pass"]
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, goal, note, *args)
    assert rc == 0 and "HELD" not in err
    assert doc is None or ("reread_hold" not in doc and doc["decision"] in ("pass", "noop")), doc
    if case in ("recurring", "no outcomes", "agent leg"):
        assert doc["reread_rows"], doc  # the reader ran and flagged; only the hold stood aside


def test_the_override_does_not_lift_a_hold(armed, tmp_path, monkeypatch, capsys):
    """guard-5593: a REREAD answer is the checkable form of "the reader is wrong"."""
    monkeypatch.setenv("CLOSURE_EVIDENCE_LEDGER_DIR", str(tmp_path))
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call",
                         "--override", "the reader is wrong")
    assert (rc, doc["decision"]) == (3, "block") and doc["override_not_applied"]
    assert not (tmp_path / "closure-evidence-overrides.jsonl").exists()
    # Control: where the re-read holds nothing, the same override still lifts the table's own refusal.
    armed.answer = '[{"row": 1, "verdict": "SHOWN", "clause": "", "why": "shown"}]'
    refused = C_NOTE.split("\n\nOUTCOME 2:")[0]
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, refused, "--override", "legacy close")
    assert (rc, doc["decision"]) == (0, "override") and doc["reread_checked"] == 1


def test_a_hold_and_a_table_refusal_print_the_table_first(armed, tmp_path, monkeypatch, capsys):
    armed.answer = C_ANSWER
    refused = C_NOTE.split("\n\nOUTCOME 2:")[0]  # outcome 2 has no row: the table refuses too
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, refused, "--reread-call")
    assert (rc, doc["decision"]) == (3, "block") and doc["problems"] and doc["reread_hold"]
    assert err.index("REFUSED") < err.index("HELD")


def test_the_hold_stops_offering_an_append_after_three_answer_blocks():
    """: a refusal that handed over a ready-to-run append got it appended unfilled 56 times."""
    held = [{"row": "1", "verdict": "NOT_SHOWN"}]
    note = C_NOTE + "".join(f'\n\nREREAD 1: "x"\n[appended:reread-answer-{k}]' for k in (1, 2))
    two = cr.hold_lines("g-374-16998", held, note, stored=True, worker=True)
    assert any("outcome_note reread-answer-3 --value-stdin" in ln for ln in two)
    assert any("--status released" in ln for ln in two)
    three = cr.hold_lines("g-374-16998", held, note + '\n\nREREAD 1: "y"\n[appended:reread-answer-3]',
                          stored=True)
    assert not any("reread-answer-" in ln for ln in three)
    assert any("outcome_note closure-fix-1 --value-stdin" in ln for ln in three)  # correcting stays open
    assert any("3 answer blocks are on the stored note already" in ln for ln in three)
    bare = cr.hold_lines("g-374-16998", held, C_NOTE, stored=False)
    assert 'REREAD 1: "<the note\'s own words that show the clause>"' in bare
    assert not any("goal-field-append.sh" in ln or "--status released" in ln for ln in bare)


def test_the_hold_stops_offering_a_correction_after_three():
    """A reader that stays wrong about a row must not keep its closer correcting it: the way out is the release."""
    note = C_NOTE + "".join(f"\n\nOUTCOME 1 (corrected): MET - {k} tests pass\n[appended:closure-fix-{k}]"
                            for k in (1, 2, 3))
    lines = cr.hold_lines("g-374-16998", [{"row": "1", "verdict": "NOT_SHOWN"}], note, stored=True, worker=True)
    assert not any("outcome_note closure-fix-" in ln for ln in lines)
    assert any("3 corrections are on the stored note already" in ln for ln in lines)
    assert any("or you cannot show it" in ln for ln in lines) and any("--status released" in ln for ln in lines)


def test_the_preflight_shows_a_hold_as_the_refusal_and_its_settle_lines_as_the_fix():
    held = [{"row": "1", "verdict": "NOT_SHOWN", "clause": "c", "why": "w",
             "answer": "the quote is under 20 characters"}]
    line = {"decision": "block", "note_source": "the record's outcome_note", "warnings": [], "problems": [],
            "reread_rows": held, "reread_checked": 2, "reread_hold_on": True, "reread_hold": held,
            "hold_remedy": ["  Settle each held row one way", 'REREAD 1: "<words>"'], "remedy": []}
    v = VP.check_closure_evidence("g-374-16998", "world", None, lambda argv, stdin: (3, json.dumps(line), ""))
    assert v["state"] == VP.FAIL and v["summary"].startswith("held by the independent re-read")
    assert any(f.startswith("OUTCOME 1 is held: the independent re-read reads it NOT_SHOWN; the answer "
                            "given did not count: the quote is under 20") for f in v["findings"])
    assert any("HOLDS this close" in f for f in v["findings"])
    assert not any("advises and never refuses" in f for f in v["findings"])
    assert v["remedy"] == "  Settle each held row one way\nREREAD 1: \"<words>\""  # no table fix
    # With the table refusing too, the table's fix leads and the hold's follows.
    both = dict(line, problems=["outcome 2 has no row"])
    v = VP.check_closure_evidence("g-374-16998", "world", None, lambda argv, stdin: (3, json.dumps(both), ""))
    assert v["summary"].startswith("refused") and v["remedy"].startswith("write or correct the evidence table")
    assert v["remedy"].endswith('REREAD 1: "<words>"')
    # A settled hold passes, and says which rows its answers settled.
    ok = {"decision": "pass", "note_source": "x", "warnings": [], "reread_hold_on": True,
          "reread_rows": held, "reread_answered": [{"row": "1", "quote": "16 tests pass, 2 RED"}]}
    v = VP.check_closure_evidence("g-1-1", "world", None, lambda argv, stdin: (0, json.dumps(ok), ""))
    assert v["state"] == VP.PASS
    assert any("OUTCOME 1 is answered by a quote from the note" in f for f in v["findings"])


# ─── the reader judges an answer () ───────────────────────────────
#
# THE DEFECT: a quote settled its row on its shape. Of 20 blind-graded zakcode closes that carried
# one, 10 were unfinished, and in 8 the unfinished part was the very one the reader had doubted.

ANSWERED = _answered(f'REREAD 1: "{Q1}" (by either probe, on Zak-Code)', f'REREAD 2: "{Q2}"')


def test_an_answer_the_reader_refuses_leaves_its_row_held(armed, tmp_path, monkeypatch, capsys):
    armed.refuse = ("2",)
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, ANSWERED, "--reread-call")
    assert (rc, doc["decision"]) == (3, "block") and [a["row"] for a in doc["reread_answered"]] == ["1"]
    [held] = doc["reread_hold"]
    assert (held["row"], held["verdict"], held["judged"]) == ("2", "NOT_SHOWN", True)
    assert "quote" not in held and "ask" not in held
    assert ("Your answer did not count: the reader does not find the clause in it (it describes the code and "
            "shows no result).") in err
    # The question carries the doubted clause, the reader's reason, the whole answer and the note.
    [q1, q2] = sorted(armed.asked)
    assert "THE PART NOT SHOWN: the lap reset at both turn starts has a test that fails" in q2
    assert "THE REVIEWER'S REASON: The two cited tests cover the two-call lap" in q2
    assert f'THE ANSWER:\n"{Q1}" (by either probe, on [harness])\n\nCLOSING NOTE:\n' in q1 and "REREAD" not in q1
    assert C_GOAL["verification"]["outcomes"][1] in q2 and "Repo: Zak-Data-Solutions/[harness]" in q2
    # The refused row is offered the correction, never a second quote.
    remedy = "\n".join(doc["hold_remedy"])
    assert "The reader has judged the answer to OUTCOME 2" in remedy and "REREAD 2:" not in remedy
    assert "outcome_note closure-fix-1 --value-stdin <<'ROWS'\nOUTCOME 2 (corrected): MET - <measured value>" in remedy


def test_the_close_replays_the_judgement_the_preflight_was_told(armed, tmp_path, monkeypatch, capsys):
    armed.refuse = ("2",)
    _gate(tmp_path, monkeypatch, capsys, C_GOAL, ANSWERED, "--reread-call")
    assert (len(armed.calls), len(armed.asked)) == (1, 2)
    armed.refuse = ()  # a new question would now be judged SHOWS
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, ANSWERED)
    assert rc == 3 and [h["row"] for h in doc["reread_hold"]] == ["2"]
    assert (len(armed.calls), len(armed.asked)) == (1, 2)
    # A changed answer is a new question; the other row's judgement is replayed.
    again = ANSWERED.replace(f'REREAD 2: "{Q2}"', f'REREAD 2: "{Q2}, all reset normally"')
    again = again.replace("lines 359-417.", "lines 359-417, all reset normally.", 1)
    armed.answer = C_ANSWER
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, again)
    assert rc == 0 and [a["row"] for a in doc["reread_answered"]] == ["1", "2"]


@pytest.mark.parametrize("case, why", [("down", "[Errno 111] Connection refused"),
                                       ("prose", "answer unparsable (24 chars)"),
                                       ("no verdict", "answer unparsable (13 chars)"),
                                       ("slow", "no answer within 0.3s")])
def test_an_answer_the_reader_could_not_judge_counts_on_its_quote_and_says_so(case, why, armed, tmp_path,
                                                                              monkeypatch, capsys):
    def ask(cfg, prompt):
        if case == "down":
            raise ConnectionRefusedError("[Errno 111] Connection refused")
        if case == "slow":
            time.sleep(60)
        return {"prose": "Yes, that seems to do it", "no verdict": '{"why": "ok"}'}.get(case, "")
    monkeypatch.setattr(cr, "post_answer", ask)
    if case == "slow":  # the rows are read first, so that the short limit meets the judging alone
        _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
        monkeypatch.setattr(cr, "CALL_S", 0.3)
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, ANSWERED, "--reread-call")
    assert (rc, doc["decision"]) == (0, "pass"), doc
    assert [a["unjudged"] for a in doc["reread_answered"]] == [why, why]
    assert f"The reader did NOT judge the answer to OUTCOME 2 ({why})" in err
    # The row nobody answered stays held: a judging that fails costs that judging alone.
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, _answered(f'REREAD 1: "{Q1}"'), "--reread-call")
    assert rc == 3 and [h["row"] for h in doc["reread_hold"]] == ["2"]


@pytest.mark.parametrize("said, verdict", [
    ('{"verdict": "DOES_NOT_SHOW", "why": "a {scoped} run"}', ("DOES_NOT_SHOW", "a {scoped} run")),
    ('{"verdict": "does not show", "why": "w"}', ("DOES_NOT_SHOW", "w")),
    ('{"verdict": "NOT_SHOWN", "why": "w"}', ("DOES_NOT_SHOW", "w")),
    ('{"verdict": "Doesn\u2019t show it", "why": "w"}', ("DOES_NOT_SHOW", "w")),
    ('{"verdict": "DOESNT_SHOW", "why": "w"}', ("DOES_NOT_SHOW", "w")),
    ('{"verdict": "DOES_NOT_SHOW", "why": "the answer only rest', ("DOES_NOT_SHOW", "")),  # cut off
    ('It SHOWS nothing of the sort. {"verdict": "DOES_NOT_SH', ("DOES_NOT_SHOW", "")),
    ("DOES_NOT_SHOW: a scoped run", ("DOES_NOT_SHOW", "")),
    ('```json\n{"verdict": "SHOWS", "why": "it DOES NOT matter"}\n```', ("SHOWS", "it DOES NOT matter")),
    ('{"verdict": "SHOWS", "why": "the count is in the no', None),
    ('{"verdict": "SHOWS", "why": "it DOES NOT mat', ("DOES_NOT_SHOW", "")),
    ('{"verdict": "SHOWS", "why": "w"} It DOES NOT matter.', ("SHOWS", "w")),
    ('{"verdict": "CANNOT_TELL", "why": "w"}', None),
    ('{"verdict": "SHOWS half of it", "why": "w"}', None),
    ("It SHOWS the part.", None),
    ("The note does not say.", None),
    ("", None),
])
def test_a_no_counts_in_any_form_and_a_yes_only_as_asked(said, verdict):
    assert cr.parse_judgement(said) == verdict


def test_answers_are_judged_side_by_side(armed, tmp_path, monkeypatch, capsys):
    both = threading.Barrier(2)

    def ask(cfg, prompt):
        both.wait(30)  # returns only while the other answer is being judged too
        return '{"verdict": "DOES_NOT_SHOW", "why": "w"}'
    monkeypatch.setattr(cr, "post_answer", ask)
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, ANSWERED, "--reread-call")
    assert rc == 3 and [h["judged"] for h in doc["reread_hold"]] == [True, True]


def test_the_read_and_the_judging_end_by_one_deadline(armed, tmp_path, monkeypatch, capsys):
    ends, bounded = [], cr._bounded
    monkeypatch.setattr(cr, "_bounded", lambda ask, cfg, prompts, deadline:
                        ends.append(deadline) or bounded(ask, cfg, prompts, deadline))
    t0 = time.monotonic()
    rc, _, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, ANSWERED, "--reread-call")
    assert rc == 0 and len(ends) == 2 and ends[0] == ends[1]
    assert t0 <= ends[0] - cr.DEADLINE_S <= time.monotonic()
    # However many calls hang, they wait together for what is left before the deadline (one after another
    # these would take a minute), and with nothing left no call is made.
    t0 = time.monotonic()
    got = bounded(lambda cfg, prompt: time.sleep(60), {}, ["p"] * 60, t0 + 1)
    assert time.monotonic() - t0 < 30 and len(got) == 60 and {why for _, why in got} <= {
        "no time left before this run's deadline", "no answer within 1s", *(f"no answer within 0.{n}s" for n in range(1, 10))}
    assert bounded(lambda cfg, prompt: "late", {}, ["p"], time.monotonic() - 1) == [
        (None, "no time left before this run's deadline")]


def test_the_deadline_counts_from_the_start_of_the_run(armed, tmp_path, monkeypatch, capsys):
    """What the gate does before the read (a store probe per cited path) comes out of the same limit, so a
    slow one cannot carry the model calls past the pre-flight's."""
    monkeypatch.setattr(cr, "DEADLINE_S", 0.3)
    monkeypatch.setattr(GATE, "scratch_advisory", lambda *a: time.sleep(0.4) or ([], "", ""))
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert rc == 0 and armed.calls == []
    assert doc["reread_advisory_error"] == "re-read call failed: no time left before this run's deadline"


def test_the_preflight_outlasts_every_model_call_of_the_gate():
    """rb-103167: a check killed by its caller's limit reads as one that did not run, without a word."""
    assert (cr.CALL_S, cr.DEADLINE_S) == (240, 480)
    assert VP.TIMEOUT_S >= cr.DEADLINE_S + 60


def test_the_preflight_says_an_answer_was_not_judged():
    line = {"decision": "pass", "note_source": "x", "warnings": [], "reread_hold_on": True, "reread_checked": 2,
            "reread_answered": [{"row": "1", "quote": "16 tests pass"},
                                {"row": "2", "quote": "2 of 2 RED", "unjudged": "HTTP 503"}]}
    v = VP.check_closure_evidence("g-1-1", "world", None, lambda argv, stdin: (0, json.dumps(line), ""))
    said = [f for f in v["findings"] if "is answered by a quote" in f]
    assert [("did not judge it: HTTP 503" in f) for f in said] == [False, True]


# ─── the reader reads the note as it stands () ────────────────────
#
# THE DEFECT: a corrected row, the fix the gate itself hands out for a stored note, left the row it
# replaced in front of the reader, which doubted it again; so did an earlier pass's release summary.

FIXED_2 = ("\n\nOUTCOME 2 (corrected): MET - test_turn_start_resets_the_lap fails with either reset line removed, "
           "2 of 2 RED. Source: tests/test_veto_stall_work_lap.py\n[appended:closure-fix-1]")
RELEASED = ("Pass 1 built the ceiling. OUTCOME 2 is still open: no test covers the reset at the turn starts.\n"
            "[appended:released-0123456789ab]")


def test_the_reader_is_shown_a_corrected_row_and_not_the_one_it_replaced():
    shown = cr.prompt_text(C_GOAL, C_NOTE + FIXED_2, MASKS, TOKEN)
    assert "OUTCOME 2 (corrected): MET - test_turn_start_resets_the_lap" in shown
    assert "OUTCOME 2: MET" not in shown and "test_ceiling_stops_a_model_that_resets_every_lap" not in shown
    assert "OUTCOME 1: MET" in shown and "_VETO_LAP_RESET_CEILING = 12" in shown and cr.HISTORY_HEAD not in shown
    # The lines under the replaced row go with it.
    longer = C_NOTE.replace("\n\nImplementation:", "\nIts log is in run-7.txt.\n\nImplementation:")
    assert "run-7.txt" in cr.prompt_text(C_GOAL, longer, MASKS, TOKEN)
    assert "run-7.txt" not in cr.prompt_text(C_GOAL, longer + FIXED_2, MASKS, TOKEN)


def test_correcting_a_stored_row_settles_the_hold(armed, tmp_path, monkeypatch, capsys):
    """End to end (rb-103282): the reader still doubts row 2 whenever it is shown the old row."""
    def post(cfg, prompt):
        old = "test_ceiling_stops_a_model_that_resets_every_lap" in prompt
        return json.dumps([{"row": 1, "verdict": "SHOWN"}, {"row": 2, "verdict": "NOT_SHOWN" if old else "SHOWN"}])
    monkeypatch.setattr(cr, "post", post)
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert rc == 3 and [h["row"] for h in doc["reread_hold"]] == ["2"]
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE + FIXED_2)
    assert (rc, doc["decision"]) == (0, "pass") and doc["reread_checked"] == 2 and armed.asked == []
    # A row held again after that is offered the next correction, not a marker the note already carries.
    again = cr.hold_lines("g-374-16998", [{"row": "2"}], C_NOTE + FIXED_2, stored=True)
    assert any("outcome_note closure-fix-2 --value-stdin" in ln for ln in again)


def test_a_quote_from_a_replaced_row_does_not_count(armed, tmp_path, monkeypatch, capsys):
    """What may be quoted is what the reader is shown: the row that stands, or an earlier pass's own words."""
    armed.answer = C_ANSWER
    note = C_NOTE + FIXED_2 + f'\n\nREREAD 1: "{Q1}"\nREREAD 2: "{Q2}"'
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, note, "--reread-call")
    assert rc == 3 and [(h["row"], h["answer"][:25]) for h in doc["reread_hold"]] == [
        ("2", "the quote is not in the n")] and len(armed.asked) == 1
    earlier = "Pass 1 ran tests/test_veto_stall_work_lap.py by either probe, 16 of 16 green."
    note = f'{earlier}\n[appended:released-0123456789ab]\n\n{C_NOTE}\n\nREREAD 1: "{earlier}"\nREREAD 2: "{Q2}"'
    rc, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, note, "--reread-call")
    assert rc == 0 and [a["row"] for a in doc["reread_answered"]] == ["1", "2"]


def test_an_earlier_pass_is_shown_as_history():
    shown = cr.prompt_text(C_GOAL, RELEASED + "\n\n" + C_NOTE, MASKS, TOKEN)
    now, history = shown.split(cr.HISTORY_HEAD)
    assert "OUTCOME 1: MET" in now and "Pass 1 built the ceiling" not in now
    assert history.strip().startswith("Pass 1 built the ceiling. OUTCOME 2 is still open")
    # A goal closed on the rows its last release wrote: those rows stand, so nothing is history.
    alone = C_NOTE + "\n[appended:released-0123456789ab]"
    assert cr.reader_note(alone) == alone
    # A release written after the rows is the newer word: the reader gets it as the note's own.
    newer = C_NOTE + "\n\n" + RELEASED
    assert cr.reader_note(newer) == newer
    # A closing summary goes above the releases it was written over, and names them; the one after it is not named.
    closed = C_NOTE + "\n[appended:closure-evidence-close-2026-12-22T09:00:00 released-0123456789ab]\n\n" + RELEASED
    now, history = cr.reader_note(closed + "\n\nOutcome 1 broke on a re-run.\n[appended:released-fedcba987654]"
                                  ).split(cr.HISTORY_HEAD)
    assert "OUTCOME 1: MET" in now and "Outcome 1 broke on a re-run." in now and "Pass 1 built" in history
    # A corrected row inside a named release never outranks the closing summary's own row.
    fixed = closed.replace(RELEASED, "OUTCOME 1 (corrected): NOT MET - 2 of 16 fail.\n\n" + RELEASED)
    now, history = cr.reader_note(fixed).split(cr.HISTORY_HEAD)
    assert "OUTCOME 1: MET" in now and "2 of 16 fail" not in now + history and "Pass 1 built" in history
    # A row that only a named release holds still stands, so its block does too.
    third = RELEASED.replace("OUTCOME 2 is still open", "OUTCOME 3: MET - 4 of 4.\nOUTCOME 2 is still open")
    assert cr.HISTORY_HEAD not in cr.reader_note(closed.replace(RELEASED, third))


# ─── an answer that does not judge every MET row (research desk, 2026-12-13) ──

ONE_OF_TWO = '[{"row": 1, "verdict": "SHOWN", "clause": "", "why": "fine"}]'
NESTED = "[" + C_ANSWER + "]"
KEYED_OUTCOME = C_ANSWER.replace('"row":', '"outcome":')


@pytest.mark.parametrize("answer, judged", [("[]", 0), (ONE_OF_TWO, 1), (NESTED, 0), (KEYED_OUTCOME, 0)])
def test_an_answer_that_skips_met_rows_is_an_error_and_is_not_cached(answer, judged, armed, tmp_path,
                                                                    monkeypatch, capsys):
    """C_NOTE has two MET rows. An answer that judges fewer of them gave findings 0, no skip
    and no error, a quiet pass, and the empty answer was cached and served again at the
    close. It is now recorded as an error and never cached."""
    armed.answer = answer
    found, checked, skipped, error, _ = cr.reread(C_GOAL, C_NOTE, tmp_path, time.monotonic() + 60)
    assert (found, skipped) == ([], "")
    assert error == "re-read answer judged %d of 2 MET rows" % judged, error
    assert not (tmp_path / "cache").exists() or not any((tmp_path / "cache").iterdir())
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert (rc, doc["decision"]) == (0, "pass")
    assert doc["reread_advisory_error"] == "re-read answer judged %d of 2 MET rows" % judged
    assert "re-read advisory not checked" in err


def test_an_answer_that_judges_every_met_row_is_unchanged(armed, tmp_path):
    """Control: the recorded answer for C_NOTE judges both rows and both fire."""
    found, checked, skipped, error, _ = cr.reread(C_GOAL, C_NOTE, tmp_path, time.monotonic() + 60)
    assert (len(found), checked, skipped, error) == (2, 2, "", "")


def test_a_row_a_short_answer_fires_still_holds(armed, tmp_path, monkeypatch, capsys):
    """An answer that judges only row 1, NOT_SHOWN, is recorded as short, and row 1 is still
    held: the coverage error does not cost the hold the fired row applies."""
    armed.answer = '[{"row": 1, "verdict": "NOT_SHOWN", "clause": "x", "why": "y"}]'
    found, checked, skipped, error, meta = cr.reread(C_GOAL, C_NOTE, tmp_path, time.monotonic() + 60)
    assert [f["row"] for f in found] == ["1"] and meta["hold"]
    assert error == "re-read answer judged 1 of 2 MET rows"
    rc, doc, err = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert doc["decision"] != "pass" and [h["row"] for h in doc["reread_hold"]] == ["1"]
    assert doc["reread_advisory_error"] == "re-read answer judged 1 of 2 MET rows"


def test_a_short_answer_that_fires_is_replayed_when_the_reader_is_down(armed, tmp_path, monkeypatch, capsys):
    # A short answer that flags a row holds the note at the pre-flight. The close must replay
    # that hold from the cache when the reader is down, as main does, not pass the note.
    armed.answer = '[{"row": 1, "verdict": "NOT_SHOWN", "clause": "x", "why": "y"}]'
    _, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE, "--reread-call")
    assert doc["decision"] != "pass"

    def down(cfg, prompt):
        raise OSError("reader down")
    monkeypatch.setattr(cr, "post", down)
    _, doc, _ = _gate(tmp_path, monkeypatch, capsys, C_GOAL, C_NOTE)
    assert doc["decision"] != "pass", doc
    assert [h["row"] for h in doc["reread_hold"]] == ["1"]
