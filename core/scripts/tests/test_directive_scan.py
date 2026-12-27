"""test_directive_scan.py -- the directive half of aspirations-select Phase 2.07 as a script.

Pins core/scripts/directive-scan.py (research item 16):
  * the two reads keep their windows and flags (ACK 24h --unhandled-only --mark-read, HONOR 96h);
  * ack: a directive whose target goals are ALL terminal is moot (HANDLED mark, no receipt); any
    other directive goes through board-ack-directive's run(); an unreadable status is not terminal;
    a failed board write exits 2;
  * honor: the set is built by goal-selector's own parse_directive_admission and
    directive_directed_at, so it agrees with the DIRECTIVE-HONOR banner on every fixture here;
  * ack --honor (item 401): both reads in one call, "HONOR: <json>" first, then ack's output unchanged;
    either half's failure is reported as its own subcommand reports it and never hides the other;
  * ack --honor --triage (item 484): Phase 2.07's board-triage scan runs third, only after an exit-0 call,
    and a scan that fails or cannot be parsed says "triage: not run" and never changes the exit code.

No daemon, no board: every board and store call is stubbed.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(alias, filename):
    spec = importlib.util.spec_from_file_location(alias, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ds = _load("directive_scan_t", "directive-scan.py")
gs = ds.selector_module()
bad = ds.ack_module()

ENV = "acme-mind"
ROSTER = {"alpha", "bravo", "zeta"}


def _d(i, tags, text="please do it", author="bravo"):
    return {"id": "msg-%s" % i, "type": "directive", "author": author, "channel": "coordination",
            "tags": tags, "text": text}


# --- the two reads -----------------------------------------------------------------------------

def _capture(monkeypatch, stdout="[]", rc=0):
    seen = []

    def run(argv, **kw):
        seen.append([str(a) for a in argv])
        return SimpleNamespace(returncode=rc, stdout=stdout, stderr="")
    monkeypatch.setattr(bad, "_run", run)
    return seen


def test_ack_read_is_the_24h_unhandled_dedup_read(monkeypatch):
    seen = _capture(monkeypatch)
    assert ds.read_directives(ds.ACK_WINDOW, ack_read=True) == []
    assert " ".join(seen[0][1:]) == ("--channel coordination --type directive --since 24h "
                                     "--unhandled-only --mark-read --json")


def test_honor_read_is_the_96h_read_with_no_receipt_flags(monkeypatch):
    seen = _capture(monkeypatch)
    ds.read_directives(ds.HONOR_WINDOW)
    assert " ".join(seen[0][1:]) == "--channel coordination --type directive --since 96h --json"


def test_a_failed_read_is_none_never_an_empty_list(monkeypatch):
    _capture(monkeypatch, rc=1)
    assert ds.read_directives(ds.HONOR_WINDOW) is None


# --- ack -----------------------------------------------------------------------------------------

def _ack_harness(statuses, ack_result=(0, "ack-posted msg-r1")):
    calls = {"ack": [], "handled": []}

    def ack(did):
        calls["ack"].append(did)
        return ack_result

    def mark(did):
        calls["handled"].append(did)
    return calls, ack, mark, (lambda gid: statuses.get(gid))


def test_all_targets_terminal_is_moot_handled_and_not_acked():
    calls, ack, mark, status = _ack_harness({"g-1-01": "completed", "g-1-02": "skipped"})
    code, lines = ds.run_ack("zeta", ENV, [_d(1, ["target:g-1-01", "target:g-1-02"])],
                             status_of=status, ack=ack, mark_handled=mark)
    assert code == 0 and calls == {"ack": [], "handled": ["msg-1"]}
    assert "moot" in lines[0] and lines[-1] == "acked 0, moot 1, declined 0, failed 0"


@pytest.mark.parametrize("statuses", [
    {"g-1-01": "completed", "g-1-02": "pending"},   # one live target
    {"g-1-01": "completed"},                         # one unreadable target: not terminal
])
def test_any_live_or_unreadable_target_is_acked(statuses):
    calls, ack, mark, status = _ack_harness(statuses)
    code, lines = ds.run_ack("zeta", ENV, [_d(1, ["target:g-1-01", "target:g-1-02"])],
                             status_of=status, ack=ack, mark_handled=mark)
    assert code == 0 and calls == {"ack": ["msg-1"], "handled": []}


def test_a_directive_with_no_targets_is_acked_not_moot():
    calls, ack, mark, status = _ack_harness({})
    ds.run_ack("zeta", ENV, [_d(1, ["zeta"])], status_of=status, ack=ack, mark_handled=mark)
    assert calls["ack"] == ["msg-1"] and calls["handled"] == []


def test_declines_and_failures_are_counted_and_a_failure_exits_2():
    calls, ack, mark, status = _ack_harness({}, ack_result=(0, "ack-declined: addressed to alpha"))
    code, lines = ds.run_ack("zeta", ENV, [_d(1, [])], status_of=status, ack=ack, mark_handled=mark)
    assert code == 0 and lines[-1] == "acked 0, moot 0, declined 1, failed 0"
    calls, ack, mark, status = _ack_harness({}, ack_result=(2, "board write failed: x"))
    code, lines = ds.run_ack("zeta", ENV, [_d(1, [])], status_of=status, ack=ack, mark_handled=mark)
    assert code == 2 and lines[-1] == "acked 0, moot 0, declined 0, failed 1"


def test_the_default_ack_is_board_ack_directive_run(monkeypatch):
    seen = []
    monkeypatch.setattr(bad, "run", lambda did, agent, env, check=False: (seen.append((did, agent, env))
                                                                          or (0, "ack-posted msg-r")))
    ds.run_ack("zeta", ENV, [_d(1, [])], status_of=lambda g: None, mark_handled=lambda d: None)
    assert seen == [("msg-1", "zeta", ENV)]


def test_goal_status_reads_one_agreed_status_or_none(monkeypatch):
    _capture(monkeypatch, stdout=json.dumps([{"id": "g-1-01", "status": "completed"}]))
    assert ds.goal_status("g-1-01") == "completed"
    _capture(monkeypatch, stdout=json.dumps([{"id": "g-1-01", "status": "completed"},
                                             {"id": "g-1-01", "status": "pending"}]))
    assert ds.goal_status("g-1-01") is None, "two records that disagree are not a verified terminal state"
    _capture(monkeypatch, rc=1)
    assert ds.goal_status("g-1-01") is None


# --- honor ---------------------------------------------------------------------------------------

def _future(h=24):
    return "expires:" + (datetime.now() + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S")


def _past():
    return "expires:" + (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")


FIXTURE = [
    _d(1, ["requires_action_by:zeta", "target:g-1-01", "bravo"]),               # to zeta
    _d(2, ["requires_action_by:alpha", "target:g-1-02", "zeta"], author="zeta"),  # zeta wrote it FOR alpha ()
    _d(3, ["zeta", "target:g-1-03", _past()]),                                  # expired
    _d(4, ["zeta", "target:g-1-04", "weight:-2.0"]),                            # a deprioritisation
    _d(5, ["target:g-1-05"], text="zeta please take this"),                     # prose, no routing tag
    _d(6, ["alpha", "target:g-1-06"], text="alpha please; zeta cannot"),        # routing tag outranks prose ()
    _d(7, ["requires_action_by:zeta@acme-mind", "target:g-1-07", _future()]),   # env-qualified, live
    _d(8, ["requires_action_by:zeta@other-mind", "target:g-1-08"]),             # another world's zeta
]


def test_honor_set_keeps_exactly_the_directives_directed_at_this_agent():
    out = ds.honor_set(FIXTURE, "zeta", ENV, ROSTER, gs=gs)
    assert out["directive_targeted_goals"] == {"g-1-01": "msg-1", "g-1-05": "msg-5", "g-1-07": "msg-7"}
    assert [d["id"] for d in out["directives"]] == ["msg-1", "msg-5", "msg-7"]


def test_honor_set_agrees_with_the_selector_banner(tmp_path, monkeypatch):
    """Positive control for the shared predicate: with no acks on the board, the banner fires for
    exactly the (directive, goal) pairs the honor set holds, on the same fixture."""
    board = tmp_path / "coordination.jsonl"
    board.write_text("\n".join(json.dumps(r) for r in FIXTURE) + "\n", encoding="utf-8")
    monkeypatch.setattr(gs, "ENVIRONMENT_ID", ENV)
    import _agents
    monkeypatch.setattr(_agents, "get_active_agents", lambda *a, **k: sorted(ROSTER))
    scored = [{"goal_id": "g-1-%02d" % i, "score": 10.0 - i} for i in range(1, 9)]
    banner = {(w["directive_id"], w["goal_id"])
              for w in gs.emit_directive_honor_banner(scored, "zeta", board_path=board)}
    honor = ds.honor_set(FIXTURE, "zeta", ENV, ROSTER, gs=gs)["directive_targeted_goals"]
    assert banner == {(did, gid) for gid, did in honor.items()}


def test_an_acked_directive_stays_in_the_honor_set():
    """The banner drops acked directives; the honor set must not (Phase 2.07: acked or not)."""
    rows = FIXTURE[:1] + [{"id": "msg-r", "type": "status", "author": "zeta", "reply_to": "msg-1",
                           "tags": ["acknowledged", "zeta"], "text": "Acknowledged directive msg-1"}]
    assert ds.honor_set(rows, "zeta", ENV, ROSTER, gs=gs)["directive_targeted_goals"] == {"g-1-01": "msg-1"}


# --- CLI -----------------------------------------------------------------------------------------

def test_main_needs_an_agent_and_a_subcommand(monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert ds.main(["ack"]) == 1
    monkeypatch.setenv("MIND_AGENT", "zeta")
    assert ds.main(["nope"]) == 1
    assert ds.main(["--help"]) == 0 and "usage" in capsys.readouterr().out


def test_honor_read_failure_says_unknown_not_empty(monkeypatch, capsys):
    monkeypatch.setenv("MIND_AGENT", "zeta")
    _capture(monkeypatch, rc=1)
    assert ds.main(["honor"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["directive_targeted_goals"] == {} and "unknown" in out["error"]


def test_ack_read_failure_exits_2_and_acks_nothing(monkeypatch, capsys):
    monkeypatch.setenv("MIND_AGENT", "zeta")
    _capture(monkeypatch, rc=1)
    monkeypatch.setattr(bad, "run", lambda *a, **k: pytest.fail("acked after a failed read"))
    assert ds.main(["ack"]) == 2


# --- ack --honor -----------------------------------------------------------------------------------

def _board(monkeypatch, ack_rc=0, honor_rc=0, ack_rows=(), honor_rows=()):
    """An injected runner: the 24h ACK read and the 96h HONOR read answer separately."""
    seen = []

    def run(argv, **kw):
        argv = [str(a) for a in argv]
        seen.append(argv)
        ack = "--mark-read" in argv
        rows = ack_rows if ack else honor_rows
        return SimpleNamespace(returncode=ack_rc if ack else honor_rc, stdout=json.dumps(list(rows)), stderr="")
    monkeypatch.setattr(bad, "_run", run)
    monkeypatch.setattr(bad, "run", lambda did, agent, env, check=False: (0, "ack-posted msg-r"))
    monkeypatch.setattr(bad, "mark_handled", lambda did: None)
    monkeypatch.setattr(ds, "_known_agents", lambda: set(ROSTER))
    monkeypatch.setattr(ds, "ENVIRONMENT_ID", ENV)
    monkeypatch.setenv("MIND_AGENT", "zeta")
    return seen


def _separate(capsys, *argvs):
    """What today's separate calls print: (codes, stdout, stderr) of each, in order."""
    out = []
    for argv in argvs:
        code = ds.main(argv)
        cap = capsys.readouterr()
        out.append((code, cap.out, cap.err))
    return out


ROWS = [_d(1, ["requires_action_by:zeta", "target:g-1-01", "bravo"])]


def test_ack_honor_prints_exactly_the_two_calls_output_in_order(monkeypatch, capsys):
    seen = _board(monkeypatch, ack_rows=ROWS, honor_rows=ROWS)
    (ack_code, ack_out, _), (honor_code, honor_out, _) = _separate(capsys, ["ack"], ["honor"])
    del seen[:]
    assert ds.main(["ack", "--honor"]) == 0 == ack_code == honor_code
    out = capsys.readouterr().out
    assert out == "HONOR: " + honor_out + ack_out
    assert json.loads(out.splitlines()[0][len("HONOR: "):])["directive_targeted_goals"] == {"g-1-01": "msg-1"}
    reads = [" ".join(a[1:]) for a in seen if a[0].endswith("board-read.sh")]
    assert reads == ["--channel coordination --type directive --since 96h --json",
                     "--channel coordination --type directive --since 24h --unhandled-only --mark-read --json"], \
        "two reads, HONOR first (a slow ack must not cost the set), each with its own window and flags"


def test_a_failed_ack_read_still_prints_the_honor_set_and_exits_2(monkeypatch, capsys):
    _board(monkeypatch, ack_rc=1, honor_rows=ROWS)
    (ack_code, ack_out, ack_err), (_, honor_out, _) = _separate(capsys, ["ack"], ["honor"])
    assert ds.main(["ack", "--honor"]) == 2 == ack_code
    cap = capsys.readouterr()
    assert cap.err == ack_err and "ACK read failed" in cap.err
    assert cap.out == "HONOR: " + honor_out + ack_out and "g-1-01" in cap.out


def test_a_failed_honor_read_keeps_the_ack_result_and_says_unknown(monkeypatch, capsys):
    _board(monkeypatch, honor_rc=1, ack_rows=ROWS)
    (_, ack_out, _), (honor_code, honor_out, _) = _separate(capsys, ["ack"], ["honor"])
    assert ds.main(["ack", "--honor"]) == 2 == honor_code
    out = capsys.readouterr().out
    assert out == "HONOR: " + honor_out + ack_out
    assert "msg-1 ack-posted" in out
    honor = json.loads(out.splitlines()[0][len("HONOR: "):])
    assert honor["directive_targeted_goals"] == {} and "unknown" in honor["error"]


def test_a_failed_board_write_in_the_ack_half_exits_2_with_the_honor_line(monkeypatch, capsys):
    _board(monkeypatch, ack_rows=ROWS, honor_rows=ROWS)
    monkeypatch.setattr(bad, "run", lambda *a, **k: (2, "board write failed: x"))
    assert ds.main(["ack", "--honor"]) == 2
    out = capsys.readouterr().out
    assert "failed 1" in out and out.splitlines()[0].startswith("HONOR: {")


@pytest.mark.parametrize("broken", ["ack_half", "honor_half"])
def test_an_exception_in_one_half_never_hides_the_other(monkeypatch, capsys, broken):
    _board(monkeypatch, ack_rows=ROWS, honor_rows=ROWS)

    def boom(*a, **k):
        raise RuntimeError("half broke")
    monkeypatch.setattr(ds, broken, boom)
    assert ds.main(["ack", "--honor"]) == 1
    cap = capsys.readouterr()
    assert "RuntimeError: half broke" in cap.err
    if broken == "ack_half":
        assert cap.out.startswith("HONOR: {") and "g-1-01" in cap.out
    else:
        assert "msg-1 ack-posted" in cap.out and "HONOR:" not in cap.out


@pytest.mark.parametrize("argv", [["honor", "--honor"], ["--honor"], ["ack", "--honor", "x"], ["ack", "--bogus"]])
def test_only_ack_takes_honor(monkeypatch, capsys, argv):
    _board(monkeypatch)
    assert ds.main(argv) == 1
    assert "usage" in capsys.readouterr().err


def test_wrapper_execs_the_script():
    text = (CORE_SCRIPTS / "directive-scan.sh").read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash")
    assert 'exec python3 "$CORE_ROOT/scripts/directive-scan.py" "$@"' in text


# --- ack --honor --triage (item 484) ---------------------------------------------------------------

SCAN_OUT = json.dumps([{"id": "msg-9", "author": "bravo", "type": "status", "text": "zeta: a question"}], indent=2) + "\n"


def _triage(monkeypatch, scan_rc=0, scan_out=SCAN_OUT, scan_err="", scan_raises=None, **board):
    """_board, plus a board-triage.sh scan the same runner answers; events records every call in order."""
    _board(monkeypatch, **board)
    board_run, events = bad._run, []

    def run(argv, **kw):
        argv = [str(a) for a in argv]
        if argv[0].endswith("board-triage.sh"):
            events.append(("scan", argv[1:], kw.get("timeout")))
            if scan_raises:
                raise scan_raises
            return SimpleNamespace(returncode=scan_rc, stdout=scan_out, stderr=scan_err)
        events.append(("read" if argv[0].endswith("board-read.sh") else "status", argv[0].rsplit("/", 1)[-1]))
        return board_run(argv, **kw)
    monkeypatch.setattr(bad, "_run", run)
    monkeypatch.setattr(bad, "run", lambda did, agent, env, check=False: (events.append(("ack", did)), (0, "ack-posted msg-r"))[1])
    return events


def _scans(events):
    return [e for e in events if e[0] == "scan"]


def test_triage_runs_the_old_scan_call_last_and_prints_it_verbatim(monkeypatch, capsys):
    events = _triage(monkeypatch, ack_rows=ROWS, honor_rows=ROWS)
    assert ds.main(["ack", "--honor"]) == 0
    before = capsys.readouterr().out
    assert _scans(events) == [], "without --triage the scan never runs"
    del events[:]
    assert ds.main(["ack", "--honor", "--triage"]) == 0
    out = capsys.readouterr().out
    assert out == before + "TRIAGE: " + SCAN_OUT.strip() + "\n", "ack --honor's output unchanged, then the scan's"
    assert [e[0] for e in events] == ["read", "read", "status", "ack", "scan"], \
        "HONOR read, ACK read, the moot test's status read, the receipt, and only then the scan"
    assert events[-1][1] == ["scan", "--begin-iteration", "--json"]
    assert json.loads(out.split("TRIAGE: ", 1)[1])[0]["id"] == "msg-9"


def test_the_scan_argv_is_one_board_triage_parses():
    import board_triage
    args = board_triage._build_parser().parse_args(list(ds.TRIAGE_ARGS))
    assert args.begin_iteration and args.as_json


def test_an_empty_scan_is_an_empty_list_not_a_failure(monkeypatch, capsys):
    _triage(monkeypatch, scan_out="[]\n")
    assert ds.main(["ack", "--honor", "--triage"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "TRIAGE: []"


@pytest.mark.parametrize("kind,why", [
    ("rc", "scan exit 1"),
    ("garbled", "not a JSON list"),
    ("object", "not a JSON list"),
    ("timeout", "timed out"),
    ("oserror", "OSError"),
])
def test_a_failed_scan_says_not_run_and_keeps_the_exit_code(monkeypatch, capsys, kind, why):
    import subprocess
    kw = {"rc": dict(scan_rc=1, scan_out="", scan_err="board-read.sh failed (rc=1): down\n"),
          "garbled": dict(scan_out="Traceback\n"),
          "object": dict(scan_out='{"error": "x"}'),
          "timeout": dict(scan_raises=subprocess.TimeoutExpired("board-triage.sh", 120)),
          "oserror": dict(scan_raises=OSError("no bash"))}[kind]
    _triage(monkeypatch, ack_rows=ROWS, honor_rows=ROWS, **kw)
    assert ds.main(["ack", "--honor", "--triage"]) == 0, "the scan never sets the exit code"
    cap = capsys.readouterr()
    last = cap.out.splitlines()[-1]
    assert last.startswith("triage: not run (") and why in last
    assert "TRIAGE:" not in cap.out, "a failed scan is never printed as a post list"
    assert "msg-1 ack-posted" in cap.out and cap.out.startswith("HONOR: {")
    if kind == "rc":
        assert "board-read.sh failed" in cap.err, "the scan's stderr is passed through"


@pytest.mark.parametrize("board", [dict(ack_rc=1, honor_rows=ROWS), dict(honor_rc=1, ack_rows=ROWS)])
def test_no_scan_after_a_failed_read(monkeypatch, capsys, board):
    events = _triage(monkeypatch, **board)
    assert ds.main(["ack", "--honor", "--triage"]) == 2
    assert _scans(events) == [], "the scan runs only after an exit-0 call"
    assert capsys.readouterr().out.splitlines()[-1].startswith("triage: not run (directive exit 2")


def test_no_scan_after_a_failed_board_write_so_a_rerun_refills_the_budget_once(monkeypatch, capsys):
    events = _triage(monkeypatch, ack_rows=ROWS, honor_rows=ROWS)
    monkeypatch.setattr(bad, "run", lambda *a, **k: (2, "board write failed: x"))
    assert ds.main(["ack", "--honor", "--triage"]) == 2
    assert _scans(events) == [] and "triage: not run" in capsys.readouterr().out
    # The skill's two ways on: re-run the ack WITHOUT --triage, then the old scan call once
    # (or the whole call again, which is the first scan). Either way --begin-iteration fires once.
    monkeypatch.setattr(bad, "run", lambda did, agent, env, check=False: (0, "ack-posted msg-r"))
    assert ds.main(["ack", "--honor"]) == 0
    assert _scans(events) == []
    assert ds.main(["ack", "--honor", "--triage"]) == 0
    assert len(_scans(events)) == 1


def test_an_exception_in_the_triage_step_says_not_run(monkeypatch, capsys):
    events = _triage(monkeypatch, ack_rows=ROWS, honor_rows=ROWS, scan_raises=RuntimeError("scan broke"))
    assert ds.main(["ack", "--honor", "--triage"]) == 0
    cap = capsys.readouterr()
    assert "RuntimeError: scan broke" in cap.err and len(_scans(events)) == 1
    assert cap.out.splitlines()[-1] == "triage: not run (RuntimeError: scan broke)"


@pytest.mark.parametrize("argv", [["ack", "--triage"], ["honor", "--triage"], ["--triage"],
                                  ["ack", "--honor", "--triage", "x"], ["ack", "--triage", "--honor"]])
def test_only_ack_honor_takes_triage(monkeypatch, capsys, argv):
    events = _triage(monkeypatch)
    assert ds.main(argv) == 1
    assert "usage" in capsys.readouterr().err and events == []


def test_select_runs_triage_in_the_directive_call_with_the_old_call_as_fallback():
    text = (CORE_SCRIPTS.parents[1] / ".claude/skills/aspirations-select/SKILL.md").read_text(encoding="utf-8")
    p207 = text[text.index("### Phase 2.07"):text.index("# Insight trigger scan")]
    assert "Bash: bash core/scripts/directive-scan.sh ack --honor --triage" in p207
    fallback = next(line for line in p207.splitlines() if "board-triage.sh scan --begin-iteration --json" in line)
    assert fallback.startswith("IF no TRIAGE: line") and "triage: not run" in fallback
    assert "re-run a failed ack WITHOUT --triage" in p207
    assert p207.count("board-triage.sh scan") == 1, "one scan call, the fallback, besides the combined call"
