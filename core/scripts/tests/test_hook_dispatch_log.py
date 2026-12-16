"""Pin : the hook dispatcher's anomaly log has a reader, and the reader is driven by the real writer.

An expired child hook fails open and the dispatcher records it ONLY in core/logs/hook-dispatcher.jsonl; once
a pair is installed the harness no longer records those timeouts at all. So the layers are:

  * the parsing and counting, against rows written by hand (every exclusion pinned);
  * the writer-to-reader seam, against rows the REAL hook_dispatch._note wrote (a renamed field reddens here);
  * one run of the real dispatcher wrapper with a child that outlives its budget, read back through
    hook_dispatch_log.report: the only layer that shows an expiry is counted and a quiet call is a COUNTED zero.
"""
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import hook_dispatch as hd  # noqa: E402
import hook_dispatch_log as hdl  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

CHILD = TESTS / "hook_dispatch_child.py"


def row(kind="timeout", command="bash $CLAUDE_PROJECT_DIR/core/scripts/presence-tick.sh", event="pre",
        ts="2026-11-03T10:00:00", sid="s-1", detail="5.0s", pid=None):
    """One log row. `pid` is left out unless given: a row without it is the shape written before the writer
    stamped the dispatcher's pid, and the tests that do not pass one keep reading that shape."""
    out = {"command": command, "kind": kind, "detail": detail, "ts": ts, "event": event, "sid": sid}
    if pid is not None:
        out["pid"] = pid
    return out


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


# --------------------------------------------------------------------------- the script a row names


@pytest.mark.parametrize("command,expected", [
    ("bash $CLAUDE_PROJECT_DIR/core/scripts/presence-tick.sh", "presence-tick.sh"),
    ("py -3 C:/work/repo/core/scripts/gate.py --flag", "gate.py"),
    ("bash C:\\work\\repo\\core\\scripts\\win-gate.sh", "win-gate.sh"),
    ("bash a-gate.sh --config other.py", "a-gate.sh"),
    ("/usr/bin/true", "true"),
    ("", "unknown"),
    (None, "unknown"),
])
def test_a_row_names_the_script_not_the_command_line(command, expected):
    assert hdl.child_name(command) == expected


def test_the_name_is_bounded():
    assert len(hdl.child_name("bash " + "x" * 300 + ".sh")) == 60


# --------------------------------------------------------------------------- parsing


def test_a_row_is_an_object_with_a_string_kind():
    lines = [json.dumps(row()).encode(), b"   ", b""]
    rows, bad = hdl.parse_lines(lines)
    assert len(rows) == 1 and rows[0]["kind"] == "timeout" and bad == 0


@pytest.mark.parametrize("line", [
    b'{"kind": "timeout", "command": "x"',  # torn
    b"7",  # valid JSON, not an object: a torn append can land on a scalar (rb-9779)
    b"[1, 2]",
    b'"a string"',
    b"null",
    b'{"command": "x"}',  # an object with no kind
    b'{"kind": 5}',
    b"\xff\xfe not utf-8",
])
def test_what_is_not_a_row_is_counted_as_malformed_and_never_as_a_row(line):
    rows, bad = hdl.parse_lines([line])
    assert rows == [] and bad == 1


# --------------------------------------------------------------------------- the incremental read


def test_no_file_is_absent_not_an_error(tmp_path):
    assert hdl.read_new(tmp_path / "nope.jsonl", 0) == ([], 0, 0, "absent")


def test_each_read_returns_only_what_was_appended_since_the_last(tmp_path):
    log = tmp_path / "l.jsonl"
    write_rows(log, [row(ts="2026-11-03T10:00:00"), row(ts="2026-11-03T10:00:01")])
    rows, bad, off, status = hdl.read_new(log, 0)
    assert (len(rows), bad, status, off) == (2, 0, "ok", log.stat().st_size)
    write_rows(log, [row(ts="2026-11-03T10:00:02")])
    rows, bad, off2, status = hdl.read_new(log, off)
    assert [r["ts"] for r in rows] == ["2026-11-03T10:00:02"] and off2 == log.stat().st_size
    assert hdl.read_new(log, off2) == ([], 0, off2, "ok")


def test_a_partial_last_line_waits_for_the_writer_to_finish_it(tmp_path):
    log = tmp_path / "l.jsonl"
    whole = json.dumps(row(ts="2026-11-03T10:00:00")) + "\n"
    second = json.dumps(row(ts="2026-11-03T10:00:01")) + "\n"
    log.write_bytes((whole + second[:20]).encode())  # bytes: the offsets asserted below count the newline as one byte
    rows, bad, off, _ = hdl.read_new(log, 0)
    assert len(rows) == 1 and bad == 0 and off == len(whole.encode())
    with open(log, "ab") as fh:
        fh.write(second[20:].encode())
    rows, bad, off, _ = hdl.read_new(log, off)
    assert [r["ts"] for r in rows] == ["2026-11-03T10:00:01"] and bad == 0


def test_a_log_that_shrank_is_read_again_from_its_start(tmp_path):
    log = tmp_path / "l.jsonl"
    write_rows(log, [row(), row(), row()])
    _, _, off, _ = hdl.read_new(log, 0)
    log.write_text(json.dumps(row(ts="2026-11-04T01:00:00")) + "\n", encoding="utf-8")  # rotated: shorter than off
    rows, _, off2, status = hdl.read_new(log, off)
    assert status == "rotated" and [r["ts"] for r in rows] == ["2026-11-04T01:00:00"] and off2 == log.stat().st_size


def test_a_line_longer_than_the_cap_is_skipped_so_the_read_still_advances(tmp_path):
    log = tmp_path / "l.jsonl"
    log.write_bytes(b"x" * 200)
    rows, bad, off, status = hdl.read_new(log, 0, max_bytes=100)
    assert (rows, bad, off, status) == ([], 1, 100, "ok")
    write_rows(log, [row()])  # the rest of the long line is junk, then a real row
    rows, bad, off, _ = hdl.read_new(log, off, max_bytes=100)
    assert len(rows) == 0 and bad == 1


def test_a_log_that_cannot_be_read_says_so_and_keeps_the_offset(tmp_path, monkeypatch):
    log = tmp_path / "l.jsonl"
    write_rows(log, [row()])

    def refuse(*_a, **_k):
        raise PermissionError("denied")

    monkeypatch.setattr(hdl, "open", refuse, raising=False)
    assert hdl.read_new(log, 17) == ([], 0, 17, "unreadable")
    monkeypatch.undo()
    monkeypatch.setattr(hdl.os.path, "getsize", refuse)
    assert hdl.read_new(log, 17) == ([], 0, 17, "unreadable")


# --------------------------------------------------------------------------- the counts


def test_the_summary_counts_by_kind_event_day_and_script():
    rows = [
        row("timeout", ts="2026-11-03T10:00:00", sid="a"),
        row("timeout", ts="2026-11-03T10:00:00", sid="a"),  # same call (ts, sid, event): one call that lost a hook
        row("timeout", command="bash $D/core/scripts/gate-b.sh", ts="2026-11-03T10:00:09", sid="a"),
        row("timeout", event="post", ts="2026-11-04T00:00:01", sid="b"),  # a post child: not a gate
        row("spawn", command="bash $D/core/scripts/gate-c.sh", ts="2026-11-04T00:00:02", sid="b"),
        row("registry-unreadable", command="*", ts="2026-11-04T00:00:03", sid="b"),
        row("exit", ts="2026-11-04T00:00:04", sid="b"),
        row("unmodelled-keys", ts="2026-11-04T00:00:05", sid="b"),
    ]
    s = hdl.summarize(rows)
    assert s["rows"] == 8
    assert s["first_ts"] == "2026-11-03T10:00:00" and s["last_ts"] == "2026-11-04T00:00:05"
    assert s["by_kind"] == {"exit": 1, "registry-unreadable": 1, "spawn": 1, "timeout": 4, "unmodelled-keys": 1}
    assert s["by_event_kind"]["post"] == {"timeout": 1}
    assert s["by_day_rows"] == {"2026-11-03": 3, "2026-11-04": 5}
    assert s["gating_children_expired"] == {"gate-b.sh": 1, "presence-tick.sh": 2}
    assert s["gating_children_not_started"] == {"gate-c.sh": 1}
    assert s["whole_registry_skipped"] == 1
    # lost a hook: (10:00:00,a,pre) once, (10:00:09,a,pre), (00:00:01,b,post), (00:00:02,b,pre), (00:00:03,b,pre)
    assert s["calls_that_lost_a_hook"] == 5 and s["calls_that_lost_a_gating_hook"] == 4
    # none of these rows has a pid, so all 8 are in the bucket keyed (ts, sid, event): 7 calls, the first two rows being one
    assert s["calls_that_wrote_a_row"] == 7
    assert s["keyed_by"] == {"pid": {"rows": 0, "calls": 0}, "no-pid": {"rows": 8, "calls": 7}}


def test_an_exit_or_an_advisory_row_is_not_a_lost_hook():
    s = hdl.summarize([row("exit"), row("invalid-answer"), row("conflicting-updatedInput"), row("payload-not-json")])
    assert s["rows"] == 4 and s["calls_that_lost_a_hook"] == 0 and s["gating_children_expired"] == {}


def test_no_rows_is_all_zeros_and_no_window():
    s = hdl.summarize([])
    assert s["rows"] == 0 and s["first_ts"] is None and s["last_ts"] is None and s["by_kind"] == {}
    assert s["calls_that_lost_a_hook"] == 0 and s["whole_registry_skipped"] == 0
    assert s["calls_that_wrote_a_row"] == 0
    assert s["keyed_by"] == {"pid": {"rows": 0, "calls": 0}, "no-pid": {"rows": 0, "calls": 0}}


# --------------------------------------------------------------------------- what counts as one call


def test_two_calls_of_one_session_inside_one_second_are_two_calls_when_their_rows_carry_a_pid():
    rows = [
        row(command="bash $D/core/scripts/gate-a.sh", pid=100),
        row(command="bash $D/core/scripts/gate-b.sh", pid=100),  # the same call: two hooks of it gave no verdict
        row(command="bash $D/core/scripts/gate-a.sh", pid=200),  # another call, same session, same second
    ]
    s = hdl.summarize(rows)
    assert (s["rows"], s["calls_that_wrote_a_row"]) == (3, 2)  # the row count and the call count side by side
    assert (s["calls_that_lost_a_hook"], s["calls_that_lost_a_gating_hook"]) == (2, 2)
    without = [{k: v for k, v in r.items() if k != "pid"} for r in rows]  # the same rows as the writer once wrote them
    assert hdl.summarize(without)["calls_that_lost_a_gating_hook"] == 1


def test_a_pid_alone_is_not_a_call():
    """A pid is reused over time: the same number at another second, on the other event, or from another session is
    another call."""
    rows = [row(pid=100), row(pid=100, ts="2026-11-03T10:00:01"), row(pid=100, event="post"), row(pid=100, sid="s-2")]
    s = hdl.summarize(rows)
    assert (s["rows"], s["calls_that_wrote_a_row"]) == (4, 4)
    assert (s["calls_that_lost_a_hook"], s["calls_that_lost_a_gating_hook"]) == (4, 3)


def test_rows_without_a_pid_keep_the_old_key_in_a_bucket_of_their_own():
    rows = [
        row(pid=100),                                   # a call with a pid
        row(),                                          # same ts, sid and event but no pid: not that call
        row(command="bash $D/core/scripts/gate-b.sh"),  # the same call as the line above, by the old key
        row(ts="2026-11-03T10:00:09"),                  # another call without a pid: another second
        row(sid="s-2"),                                 # another: the same second, another session
        row(event="post"),                              # another: the same second and session, the other event
    ]
    s = hdl.summarize(rows)
    assert s["keyed_by"] == {"pid": {"rows": 1, "calls": 1}, "no-pid": {"rows": 5, "calls": 4}}
    assert (s["rows"], s["calls_that_wrote_a_row"]) == (6, 5)
    assert s["calls_that_lost_a_gating_hook"] == 4  # the post call is the fifth call but no gate


def test_every_row_lands_in_exactly_one_bucket():
    """Rows keyed by pid and rows without one add up to the rows, and their calls to the calls: a row that fell out
    of both buckets would be absent from every count and nothing would say so (rb-6685)."""
    rows = [
        row(command="bash $D/core/scripts/gate-a.sh", pid=7), row(command="bash $D/core/scripts/gate-b.sh", pid=7),
        row(command="bash $D/core/scripts/gate-a.sh", pid=8), row(command="bash $D/core/scripts/gate-b.sh", pid=8),
        row(command="bash $D/core/scripts/gate-a.sh"), row(command="bash $D/core/scripts/gate-b.sh"),
        row(command="bash $D/core/scripts/gate-a.sh", ts="2026-11-03T10:00:09"),
    ]
    s = hdl.summarize(rows)
    k = s["keyed_by"]
    assert s["rows"] == 7 and s["calls_that_wrote_a_row"] == 4
    assert k == {"pid": {"rows": 4, "calls": 2}, "no-pid": {"rows": 3, "calls": 2}}
    assert k["pid"]["rows"] + k["no-pid"]["rows"] == s["rows"]
    assert k["pid"]["calls"] + k["no-pid"]["calls"] == s["calls_that_wrote_a_row"]


@pytest.mark.parametrize("pid", [None, "100", True, 1.5, [100]])
def test_a_pid_that_is_not_an_integer_names_no_call(pid):
    assert hdl.call_key(dict(row(), pid=pid))[0] == "no-pid"
    assert hdl.call_key(dict(row(), pid=100))[0] == "pid"


def test_a_row_whose_key_fields_are_not_scalars_is_counted_and_never_raises():
    """A row can carry any JSON in a field, and the watchdog probe counts a whole tick's rows in one call: a key that
    cannot be hashed would take every real expiry beside it down with it."""
    poison = {"kind": "exit", "ts": [1], "sid": {"a": 1}, "event": "pre"}
    rows = [poison, dict(poison), dict(row("timeout"), sid=["s"], pid=7), row("timeout")]
    s = hdl.summarize(rows)
    # two equal poison rows are one call; the pid row and the plain row are one call each
    assert (s["rows"], s["calls_that_wrote_a_row"], s["calls_that_lost_a_gating_hook"]) == (4, 3, 2)


@pytest.mark.parametrize("status,count,marks,expected", [
    ("unreadable", 5, {"pre": 1.0, "post": 1.0}, "log_unreadable"),
    ("ok", 3, {"pre": None, "post": None}, "rows"),
    ("ok", 0, {"pre": 1.0, "post": None}, "quiet_dispatcher_live"),
    ("absent", 0, {"pre": None, "post": 1.0}, "quiet_dispatcher_live"),
    ("absent", 0, {"pre": None, "post": None}, "blind_no_dispatcher_evidence"),
])
def test_a_zero_is_a_counted_zero_only_beside_a_live_dispatcher(status, count, marks, expected):
    assert hdl.verdict(status, count, marks) == expected


# --------------------------------------------------------------------------- the real writer into the reader


def _checkout(tmp_path, fires=True):
    root = tmp_path / "checkout"
    (root / "core" / "logs").mkdir(parents=True)
    if fires:
        (root / "core" / "logs" / "hook-fires").mkdir()
    return root


def test_rows_written_by_the_real_writer_are_read_back_whole(tmp_path):
    """The reader returns every key the writer wrote, and the writer wrote exactly these seven.

    The key set is pinned with == ON PURPOSE: the log is a persistent record with readers (this module, the
    watchdog probe, the census), so a key that appears or vanishes unannounced must redden here. It grew from
    six to seven when the writer began stamping pid (g-115-13874); the next legitimate key restates this
    literal at its new size (guard-4223) and does not relax it to a subset.
    """
    root = _checkout(tmp_path)
    env = {"CLAUDE_PROJECT_DIR": str(root), "MIND_SID": "sid-77"}
    hd._note(env, "pre", [
        {"command": "bash $CLAUDE_PROJECT_DIR/core/scripts/presence-tick.sh", "kind": "timeout", "detail": "5.0s"},
        {"command": "*", "kind": "registry-unreadable", "detail": "boom"},
    ])
    rows, bad, _, status = hdl.read_new(root / "core" / "logs" / "hook-dispatcher.jsonl", 0)
    assert (len(rows), bad, status) == (2, 0, "ok")
    assert rows[0]["kind"] == "timeout" and rows[0]["event"] == "pre" and rows[0]["sid"] == "sid-77"
    assert hdl.child_name(rows[0]["command"]) == "presence-tick.sh"
    assert set(rows[0]) == {"command", "kind", "detail", "ts", "event", "sid", "pid"}


def test_a_call_with_nothing_to_report_leaves_a_sentinel_and_no_log_which_reads_as_a_counted_zero(tmp_path):
    root = _checkout(tmp_path)
    hd._note({"CLAUDE_PROJECT_DIR": str(root)}, "pre", [])
    out = hdl.report(str(root))
    assert out["log"]["status"] == "absent" and out["summary"]["rows"] == 0
    assert out["sentinels"]["pre"] is not None and out["sentinels"]["post"] is None
    assert out["verdict"] == "quiet_dispatcher_live"


def test_no_log_directory_means_the_writer_wrote_nothing_and_the_zero_is_blind(tmp_path):
    root = tmp_path / "bare"
    root.mkdir()
    hd._note({"CLAUDE_PROJECT_DIR": str(root)}, "pre", [{"command": "x", "kind": "timeout", "detail": "1s"}])
    assert hdl.report(str(root))["verdict"] == "blind_no_dispatcher_evidence"


# --------------------------------------------------------------------------- the launch ledger (the denominator of a rate)


def _write_launches(root, files, day="2026-11-03"):
    """The ledger's files named the way the writer names them: {file name: calls}, one byte a call."""
    folder = root / "core" / "logs" / "hook-launches" / day
    folder.mkdir(parents=True, exist_ok=True)
    for name, calls in files.items():
        (folder / name).write_bytes(b"." * calls)


def test_the_ledger_the_real_writer_left_is_read_back_as_calls_and_children_started(tmp_path):
    root = _checkout(tmp_path)
    for event, tool, n in [("pre", "Bash", 3)] * 2 + [("pre", "Edit", 2), ("post", "Bash", 1)]:
        hd._note({"CLAUDE_PROJECT_DIR": str(root)}, event, [], {"tool": tool, "n": n})
    out = hdl.read_launches(str(root))
    day = time.strftime("%Y-%m-%d")
    assert (out["status"], out["days"], out["files"], out["unparsed"]) == ("ok", [day], 3, 0)
    assert out["by_event"]["pre"] == {"calls": 3, "children_started": 8, "by_tool": {
        "Bash": {"calls": 2, "children_started": 6, "widths": {"3": 2}},
        "Edit": {"calls": 1, "children_started": 2, "widths": {"2": 1}}}}
    assert out["by_event"]["post"] == {"calls": 1, "children_started": 1, "by_tool": {
        "Bash": {"calls": 1, "children_started": 1, "widths": {"1": 1}}}}
    assert out["by_day"] == {day: {"pre": {"calls": 3, "children_started": 8}, "post": {"calls": 1, "children_started": 1}}}


def test_one_tool_that_started_different_numbers_of_children_keeps_each_width(tmp_path):
    root = _checkout(tmp_path)
    _write_launches(root, {"pre.19.Bash": 5, "pre.18.Bash": 2})  # a registry that changed part way through a day
    bash = hdl.read_launches(str(root))["by_event"]["pre"]["by_tool"]["Bash"]
    assert bash == {"calls": 7, "children_started": 19 * 5 + 18 * 2, "widths": {"18": 2, "19": 5}}


def test_no_ledger_folder_is_an_absent_reading_and_not_a_count_of_zero(tmp_path):
    root = _checkout(tmp_path)
    out = hdl.read_launches(str(root))
    assert out["status"] == "absent" and out["days"] == [] and out["by_event"] == {} and out["by_day"] == {}
    assert hdl.report(str(root))["launches"]["status"] == "absent"


def test_a_name_the_ledger_does_not_write_is_counted_as_unparsed_and_never_added_to_a_count(tmp_path):
    root = _checkout(tmp_path)
    _write_launches(root, {"pre.2.Bash": 4, "readme.txt": 3, "pre.x.Bash": 3, "mid.2.Bash": 3, "pre.2.": 3,
                           "pre.2.a.b": 3, "post.12345.Bash": 3})
    out = hdl.read_launches(str(root))
    assert (out["files"], out["unparsed"]) == (1, 6)
    assert out["by_event"] == {"pre": {"calls": 4, "children_started": 8, "by_tool": {
        "Bash": {"calls": 4, "children_started": 8, "widths": {"2": 4}}}}}


def test_a_day_folder_that_cannot_be_listed_is_unparsed_and_is_not_a_day_read(tmp_path):
    root = _checkout(tmp_path)
    _write_launches(root, {"pre.1.Bash": 1}, day="2026-11-03")
    (root / "core" / "logs" / "hook-launches" / "2026-11-04").write_text("a file where a day folder goes", encoding="utf-8")
    out = hdl.read_launches(str(root))
    assert out["days"] == ["2026-11-03"] and out["unparsed"] == 1 and out["by_event"]["pre"]["calls"] == 1


def test_since_reads_only_the_days_from_that_day_on(tmp_path):
    root = _checkout(tmp_path)
    _write_launches(root, {"pre.2.Bash": 3}, day="2026-11-02")
    _write_launches(root, {"pre.2.Bash": 5}, day="2026-11-03")
    out = hdl.read_launches(str(root), since="2026-11-03")
    assert out["days"] == ["2026-11-03"] and out["by_event"]["pre"]["calls"] == 5
    assert hdl.read_launches(str(root))["by_event"]["pre"]["calls"] == 8
    assert hdl.report(str(root), since="2026-11-03")["launches"]["by_event"]["pre"]["calls"] == 5


def test_the_report_puts_the_days_gating_timeouts_beside_the_children_the_ledger_says_started(tmp_path):
    root = _checkout(tmp_path)
    write_rows(root / "core" / "logs" / "hook-dispatcher.jsonl", [
        row("timeout", ts="2026-11-03T10:00:00"), row("timeout", ts="2026-11-03T11:00:00", command="bash $D/core/scripts/gate-b.sh"),
        row("timeout", ts="2026-11-04T00:00:01"),
        row("timeout", event="post", ts="2026-11-03T12:00:00"),   # the post event is not a gate
        row("spawn", ts="2026-11-03T13:00:00"),                   # never started: not a timeout, and not in the ledger
        dict(row("timeout"), ts=None),                            # no day to count it on
    ])
    _write_launches(root, {"pre.19.Bash": 10, "pre.13.Edit": 4, "post.7.Bash": 10}, day="2026-11-03")
    _write_launches(root, {"pre.19.Bash": 2}, day="2026-11-04")
    out = hdl.report(str(root))
    assert out["summary"]["gating_timeouts_by_day"] == {"2026-11-03": 2, "2026-11-04": 1}
    assert out["launches"]["by_day"]["2026-11-03"]["pre"] == {"calls": 14, "children_started": 19 * 10 + 13 * 4}
    assert out["launches"]["by_day"]["2026-11-04"]["pre"] == {"calls": 2, "children_started": 38}


# --------------------------------------------------------------------------- the two kinds of ledger file that are not tool calls ()
#
# <Event>.1.<script> is one byte per firing of a session-level hook script (written from bash, _hook_launch_count.sh) and rule.1.<name> is one
# byte per Read of a rule file (written by the dispatcher, hook_dispatch._rule_read). They share the day folders with the tool calls and are
# read under keys of their own, so the tool-call tables read as they did. test_hook_launch_count.py drives the bash writer into this reader.

PLANTED = {"2026-11-10": {"Stop.1.stop-hook": 4, "Stop.1.assistant-carrier-hook": 4, "PreCompact.1.precompact-serialize": 1,
                          "SessionStart.1.sessionstart-orchestrator": 2, "rule.1.verify-before-assuming": 3, "rule.1.self": 1,
                          "pre.19.Bash": 7},
           "2026-11-11": {"Stop.1.stop-hook": 5, "rule.1.verify-before-assuming": 2}}


def _plant(root, spec=PLANTED):
    for day, files in spec.items():
        _write_launches(root, files, day=day)


def test_a_planted_day_of_hook_and_rule_files_reads_back_its_exact_counts(tmp_path):
    root = _checkout(tmp_path)
    _plant(root)
    out = hdl.read_launches(str(root))
    assert out["session_hooks"] == {"files": 5, "by_hook": {
        "Stop/stop-hook": {"calls": 9, "first_day": "2026-11-10", "by_day": {"2026-11-10": 4, "2026-11-11": 5}},
        "Stop/assistant-carrier-hook": {"calls": 4, "first_day": "2026-11-10", "by_day": {"2026-11-10": 4}},
        "PreCompact/precompact-serialize": {"calls": 1, "first_day": "2026-11-10", "by_day": {"2026-11-10": 1}},
        "SessionStart/sessionstart-orchestrator": {"calls": 2, "first_day": "2026-11-10", "by_day": {"2026-11-10": 2}}}}
    assert out["rule_reads"] == {"files": 3, "by_rule": {
        "verify-before-assuming": {"calls": 5, "first_day": "2026-11-10", "by_day": {"2026-11-10": 3, "2026-11-11": 2}},
        "self": {"calls": 1, "first_day": "2026-11-10", "by_day": {"2026-11-10": 1}}}}


def test_the_tool_call_tables_read_as_they_did_with_the_two_kinds_beside_them(tmp_path):
    root = _checkout(tmp_path)
    _plant(root)
    bare = _checkout(tmp_path / "bare")
    _write_launches(bare, {"pre.19.Bash": 7}, day="2026-11-10")
    out, without = hdl.read_launches(str(root)), hdl.read_launches(str(bare))
    assert (out["files"], out["unparsed"]) == (1, 0)
    assert out["by_event"] == {"pre": {"calls": 7, "children_started": 133, "by_tool": {
        "Bash": {"calls": 7, "children_started": 133, "widths": {"19": 7}}}}}
    assert out["by_day"] == {"2026-11-10": {"pre": {"calls": 7, "children_started": 133}}}
    assert [out[k] for k in ("files", "unparsed", "by_day", "by_event")] == [without[k] for k in ("files", "unparsed", "by_day", "by_event")]
    assert without["session_hooks"] == {"files": 0, "by_hook": {}} and without["rule_reads"] == {"files": 0, "by_rule": {}}


def test_since_opens_the_window_for_the_two_kinds_too(tmp_path):
    root = _checkout(tmp_path)
    _plant(root)
    out = hdl.read_launches(str(root), since="2026-11-11")
    assert out["session_hooks"]["by_hook"] == {"Stop/stop-hook": {"calls": 5, "first_day": "2026-11-11", "by_day": {"2026-11-11": 5}}}
    assert out["rule_reads"]["by_rule"] == {"verify-before-assuming": {"calls": 2, "first_day": "2026-11-11", "by_day": {"2026-11-11": 2}}}
    assert hdl.report(str(root), since="2026-11-11")["launches"]["session_hooks"] == out["session_hooks"]


def test_the_command_line_prints_both_kinds_with_per_name_totals(tmp_path, capsys):
    root = _checkout(tmp_path)
    _plant(root)
    assert hdl.main(["--root", str(root), "--since", "2026-11-10"]) == 0
    launches = json.loads(capsys.readouterr().out)["launches"]
    assert launches["session_hooks"]["by_hook"]["Stop/stop-hook"]["calls"] == 9
    assert launches["rule_reads"]["by_rule"]["verify-before-assuming"]["calls"] == 5
    assert launches["rule_reads"]["by_rule"]["self"]["calls"] == 1


def test_names_neither_writer_produces_stay_unparsed_beside_the_two_kinds(tmp_path):
    root = _checkout(tmp_path)
    _write_launches(root, {"Stop.1.stop-hook": 2, "stop.1.stop-hook": 3, "STOP.1.stop-hook": 3, "Stop.1.stop-hook.bak": 3, "Stop.1.": 3,
                           "Stop.x.stop-hook": 3, "Rule.1.self": 3, "rule.1.a.b": 3, "Sideways.1.x": 3, "rule.12345.self": 3})
    # : on a case-insensitive filesystem the three case variants of Stop.1.stop-hook collide into one file,
    # so the number of files that exist is 8, not the 10 named above. Derive the expectation from the names that exist,
    # not from the literal list: Linux keeps 9 (no collision, the original number); Windows gets 8 (one collision).
    day_dir = root / "core" / "logs" / "hook-launches" / "2026-11-03"
    actual_names = {f.name for f in day_dir.iterdir()}
    expected_unparsed = len(actual_names) - 1  # one parsed file (the Stop.1.stop-hook that survives), rest unparsed
    # The collision changes what the surviving file HOLDS too: each later case variant overwrites the one file, so it ends
    # with the last variant's 3 calls, not the 2 written first (measured on Windows 2026-12-15). Linux keeps 2.
    expected_calls = 2 if "stop.1.stop-hook" in actual_names else 3
    out = hdl.read_launches(str(root))
    assert (out["files"], out["unparsed"]) == (0, expected_unparsed)
    assert out["session_hooks"] == {"files": 1, "by_hook": {
        "Stop/stop-hook": {"calls": expected_calls, "first_day": "2026-11-03", "by_day": {"2026-11-03": expected_calls}}}}
    assert out["rule_reads"] == {"files": 0, "by_rule": {}}


def test_the_rule_entry_the_real_writer_left_is_read_back_by_name(tmp_path):
    root = _checkout(tmp_path)
    for _ in range(2):
        hd._note({"CLAUDE_PROJECT_DIR": str(root)}, "post", [], {"tool": "Read", "n": 0, "rule": "self"})
    out, day = hdl.read_launches(str(root)), time.strftime("%Y-%m-%d")
    assert out["rule_reads"]["by_rule"] == {"self": {"calls": 2, "first_day": day, "by_day": {day: 2}}}
    assert out["by_event"]["post"]["by_tool"]["Read"]["calls"] == 2  # the tool's own entry is still written


def test_mutation_proof_a_reader_that_knows_only_the_tool_events_leaves_the_two_kinds_unparsed(tmp_path, monkeypatch):
    root = _checkout(tmp_path)
    _plant(root)
    monkeypatch.setattr(hdl, "_LAUNCH_NAME_RE", hdl.re.compile(r"(%s)\.([0-9]{1,4})\.([^.]{1,80})" % "|".join(hdl.EVENTS)))
    out = hdl.read_launches(str(root))
    assert out["session_hooks"]["by_hook"] == {} and out["rule_reads"]["by_rule"] == {}
    assert out["unparsed"] == 8  # the 5 hook files and 3 rule files the old pattern cannot read, none of them dropped


# --------------------------------------------------------------------------- the real dispatcher process


def _registry(root, behavior_name, timeout):
    spec = root / "spec.json"
    spec.write_text(json.dumps({"ok": {}, "slow": {"sleep": 4}}), encoding="utf-8")
    command = "%s %s %s %s" % (shlex.quote(sys.executable), shlex.quote(str(CHILD)), behavior_name, shlex.quote(str(spec)))
    reg = root / "registry.json"
    reg.write_text(json.dumps({"schema": 1, "hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": timeout}]}]}}), encoding="utf-8")
    return reg


def _call_dispatcher(root, reg):
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.update({"CLAUDE_PROJECT_DIR": str(root), "HOOK_DISPATCHER_REGISTRY": str(reg),
                "HOOK_DISPATCHER_SEMANTICS": "parallel", "MIND_SID": "sid-e2e"})
    payload = {"session_id": "s-1", "cwd": str(root), "hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": "echo hi"}, "tool_use_id": "t-1"}
    return subprocess.run([BASH, (SCRIPTS / "hook-dispatcher.sh").as_posix(), "pre"], input=json.dumps(payload).encode(),
                          capture_output=True, env=env, timeout=60)


def test_a_child_that_outlives_its_budget_is_counted_and_a_quiet_call_is_a_counted_zero(tmp_path):
    root = _checkout(tmp_path)
    quiet = _call_dispatcher(root, _registry(root, "ok", 5))
    assert quiet.returncode == 0, quiet.stderr
    before = hdl.report(str(root))
    assert before["summary"]["rows"] == 0 and before["verdict"] == "quiet_dispatcher_live"

    expiring = _call_dispatcher(root, _registry(root, "slow", 1))
    assert expiring.returncode == 0, expiring.stderr  # the call went on without the hook: it failed OPEN
    after = hdl.report(str(root))
    assert after["verdict"] == "rows" and after["log"]["malformed_lines"] == 0
    assert after["summary"]["by_event_kind"]["pre"] == {"timeout": 1}
    assert after["summary"]["gating_children_expired"] == {"hook_dispatch_child.py": 1}
    assert after["summary"]["calls_that_lost_a_gating_hook"] == 1


def test_two_real_dispatcher_processes_in_one_second_read_as_two_calls(tmp_path):
    """Rows from real writer processes, not hand-built ones: each call wrote two rows (two hooks that cannot start)
    under its own pid. Giving the rows one ts is what two calls inside one second look like; the reader still counts
    two calls where (ts, sid, event) alone counts one."""
    root = _checkout(tmp_path)
    reg = root / "registry.json"
    reg.write_text(json.dumps({"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "/nonexistent/hook-a"}, {"type": "command", "command": "/nonexistent/hook-b"}]}]}}),
        encoding="utf-8")
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), HOOK_DISPATCHER_REGISTRY=str(reg),
               HOOK_DISPATCHER_SEMANTICS="sequential", MIND_SID="sid-e2e")
    env.pop("CLAUDECODE", None)
    body = json.dumps({"session_id": "s-1", "cwd": str(root), "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": "echo hi"}, "tool_use_id": "t-1"}).encode()
    # both processes exist before either answers, so their pids cannot be one recycled number
    procs = [subprocess.Popen([BASH, (SCRIPTS / "hook-dispatcher.sh").as_posix(), "pre"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) for _ in range(2)]
    for proc in procs:
        _, err = proc.communicate(body, timeout=60)
        assert proc.returncode == 0, err
    rows, bad, status = hdl.read_all(root / "core" / "logs" / "hook-dispatcher.jsonl")
    assert (len(rows), bad, status) == (4, 0, "ok") and len({r["pid"] for r in rows}) == 2
    same_second = [dict(r, ts="2026-11-03T10:00:00") for r in rows]
    s = hdl.summarize(same_second)
    assert (s["rows"], s["calls_that_wrote_a_row"], s["calls_that_lost_a_gating_hook"]) == (4, 2, 2)
    assert s["keyed_by"] == {"pid": {"rows": 4, "calls": 2}, "no-pid": {"rows": 0, "calls": 0}}
    unkeyed = hdl.summarize([{k: v for k, v in r.items() if k != "pid"} for r in same_second])
    assert unkeyed["calls_that_lost_a_gating_hook"] == 1


def test_since_keeps_only_the_days_asked_for(tmp_path):
    root = _checkout(tmp_path)
    write_rows(root / "core" / "logs" / "hook-dispatcher.jsonl", [
        row(ts="2026-11-01T10:00:00"), row(ts="2026-11-02T10:00:00"), row(ts="2026-11-03T10:00:00")])
    assert hdl.report(str(root))["summary"]["rows"] == 3
    out = hdl.report(str(root), since="2026-11-02")
    assert out["summary"]["rows"] == 2 and out["summary"]["first_ts"] == "2026-11-02T10:00:00"


def test_the_command_line_prints_the_report_for_a_root(tmp_path):
    root = _checkout(tmp_path)
    write_rows(root / "core" / "logs" / "hook-dispatcher.jsonl", [row()])
    done = subprocess.run([sys.executable, str(SCRIPTS / "hook_dispatch_log.py"), "--root", str(root)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    doc = json.loads(done.stdout)
    assert doc["verdict"] == "rows" and doc["summary"]["gating_children_expired"] == {"presence-tick.sh": 1}


# --------------------------------------------------------------------------- a log bigger than one read


def test_read_all_reads_a_log_that_needs_many_steps_to_its_end(tmp_path):
    log = tmp_path / "l.jsonl"
    write_rows(log, [row(ts="2026-11-03T10:00:%02d" % i) for i in range(40)])
    rows, bad, status = hdl.read_all(log, max_bytes=500)  # about two rows a step
    assert (len(rows), bad, status) == (40, 0, "ok") and rows[-1]["ts"] == "2026-11-03T10:00:39"


def test_read_all_on_nothing_or_on_a_torn_tail_ends_instead_of_looping(tmp_path):
    assert hdl.read_all(tmp_path / "absent.jsonl") == ([], 0, "absent")
    log = tmp_path / "l.jsonl"
    log.write_text("", encoding="utf-8")
    assert hdl.read_all(log) == ([], 0, "ok")
    log.write_text(json.dumps(row()) + "\n" + '{"kind": "timeout", "comm', encoding="utf-8")
    rows, bad, _ = hdl.read_all(log, max_bytes=300)  # a cap above one row, or the first row reads as "a line longer than the cap"
    assert len(rows) == 1 and bad == 0  # the torn tail waits; it is neither a row nor counted as malformed


def test_the_report_counts_every_row_of_a_log_bigger_than_one_read(tmp_path):
    """The first draft read 8 MiB and stopped, so a long-lived log under-counted without saying so."""
    root = _checkout(tmp_path)
    line = json.dumps(row()) + "\n"
    n = (hdl.MAX_READ_BYTES // len(line)) * 2 + 5
    (root / "core" / "logs" / "hook-dispatcher.jsonl").write_text(line * n, encoding="utf-8")
    assert (root / "core" / "logs" / "hook-dispatcher.jsonl").stat().st_size > 2 * hdl.MAX_READ_BYTES
    assert hdl.report(str(root))["summary"]["rows"] == n


# --------------------------------------------------------------------------- the census carries a copy of the row reader


def _census_module():
    """The world census script, or None where the world has no copy of it (then the parity tests skip)."""
    try:
        from _paths import WORLD_DIR
        path = Path(str(WORLD_DIR)) / "audit-reports" / "g-115-8878" / "scripts" / "hook-timing-census.py"
    except Exception:  # noqa: BLE001 -- no resolvable world is the same answer as no script
        return None
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location("hook_timing_census_copy", path)
    mod = importlib.util.module_from_spec(spec)
    wrote, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # the world directory is a synced store: no __pycache__ beside the script
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = wrote
    return mod


@pytest.fixture
def census():
    mod = _census_module()
    if mod is None:
        pytest.skip("this box has no world copy of the timeout census script")
    return mod


def test_the_census_copy_of_the_row_parser_agrees_with_this_one(census):
    lines = [json.dumps(row()).encode(), b"7", b'{"kind": "timeout", "command": "torn', b"[1]", b'{"command": "x"}',
             b'{"kind": 5}', b"", b"\xff\xfe", json.dumps(row("registry-unreadable", command="*")).encode()]
    assert census.parse_dispatcher_lines(lines) == hdl.parse_lines(lines)


@pytest.mark.parametrize("command", [
    "bash $CLAUDE_PROJECT_DIR/core/scripts/presence-tick.sh", "py -3 C:/work/repo/core/scripts/gate.py --flag",
    "bash C:\\work\\repo\\core\\scripts\\win-gate.sh", "bash a-gate.sh --config other.py", "/usr/bin/true", "*", "", None,
])
def test_the_census_names_a_script_as_this_module_does(census, command):
    assert census.child_name(command) == hdl.child_name(command)


def test_the_census_and_this_module_agree_on_which_kinds_lose_a_gate(census):
    assert set(census.DISPATCHER_LOST) == set(hdl.WHOLE_REGISTRY + hdl.CHILD_NO_VERDICT)
    assert set(census.DISPATCHER_WHOLE) == set(hdl.WHOLE_REGISTRY)


def test_the_census_and_this_module_name_the_same_buckets(census):
    assert census.CALL_KEYS == hdl.CALL_KEYS == ("pid", "no-pid")


@pytest.mark.parametrize("r", [
    row(pid=100), row(), dict(row(), pid=None), dict(row(), pid="100"), dict(row(), pid=True), dict(row(), pid=0),
    row(pid=100, event="post"), row(pid=100, ts=None), row(pid=100, sid=None), {"kind": "timeout"},
    dict(row(), ts=[1]), dict(row(), sid={"a": 1}, pid=7), dict(row(), event=["pre"], pid=7),
])
def test_the_census_copy_of_the_call_key_agrees_with_this_one(census, r):
    assert census.call_key(r) == hdl.call_key(r)


def test_the_census_and_this_module_count_the_same_gating_calls_and_scripts(census):
    rows = [
        row("timeout", ts="2026-11-03T10:00:00", sid="a"), row("timeout", ts="2026-11-03T10:00:00", sid="a"),
        row("timeout", command="bash $D/core/scripts/gate-b.sh", ts="2026-11-03T10:00:09", sid="a"),
        row("timeout", event="post", ts="2026-11-04T00:00:01", sid="b"),
        row("spawn", command="bash $D/core/scripts/gate-c.sh", ts="2026-11-04T00:00:02", sid="b"),
        row("registry-unreadable", command="*", ts="2026-11-04T00:00:03", sid="b"),
        row("registry-unreadable", command="*", event="post", ts="2026-11-04T00:00:04", sid="b"),
        row("exit", ts="2026-11-04T00:00:05", sid="b"),
    ]
    theirs, ours = census.analyze_dispatcher(rows, []), hdl.summarize(rows)
    assert sum(d["dispatcher_calls_with_gating_loss_min"] for d in theirs["by_day"].values()) == ours["calls_that_lost_a_gating_hook"]
    lossy_rows = [r for r in rows if r["event"] == "pre" and r["kind"] in hdl.WHOLE_REGISTRY + hdl.CHILD_NO_VERDICT]
    assert sum(d["dispatcher_rows_with_gating_loss"] for d in theirs["by_day"].values()) == len(lossy_rows) == 5
    assert theirs["gating_children_expired"] == ours["gating_children_expired"]
    assert theirs["by_kind"] == ours["by_kind"] and theirs["first_ts"] == ours["first_ts"] and theirs["last_ts"] == ours["last_ts"]
    assert theirs["calls_that_wrote_a_row"] == ours["calls_that_wrote_a_row"] and theirs["keyed_by"] == ours["keyed_by"]


def test_the_census_and_this_module_count_the_same_calls_when_rows_carry_a_pid(census):
    gate_a, gate_b = "bash $D/core/scripts/gate-a.sh", "bash $D/core/scripts/gate-b.sh"
    rows = [
        row(command=gate_a, pid=100), row(command=gate_b, pid=100),             # one call, two hooks
        row(command=gate_a, pid=200),                                           # another call, same session, same second
        row(command=gate_a, pid=100, ts="2026-11-03T10:00:09"),                 # the pid again, nine seconds on
        row(command=gate_a, pid=100, event="post"),                             # a post event
        row(), row(command=gate_b), row(ts="2026-11-04T00:00:02"),              # no pid: the old key
    ]
    theirs, ours = census.analyze_dispatcher(rows, []), hdl.summarize(rows)
    assert theirs["rows"] == ours["rows"] == 8
    assert theirs["calls_that_wrote_a_row"] == ours["calls_that_wrote_a_row"] == 6
    assert theirs["keyed_by"] == ours["keyed_by"] == {"pid": {"rows": 5, "calls": 4}, "no-pid": {"rows": 3, "calls": 2}}
    per_day = sum(d["dispatcher_calls_with_gating_loss_min"] for d in theirs["by_day"].values())
    assert per_day == ours["calls_that_lost_a_gating_hook"] == 5


def test_the_census_prints_no_interval_where_the_dispatcher_side_is_blind_and_a_counted_zero_where_it_is_live(census, tmp_path):
    recs = [census._syn("2026-11-03T09:00:01.000Z", "hook_cancelled", "PreToolUse:Bash", 5200, True, 5000, "t1"),
            census._syn("2026-11-03T09:00:02.000Z", "hook_success", "PreToolUse:Bash", 300, None, None, "t2")]
    log = tmp_path / "core" / "logs" / "hook-dispatcher.jsonl"
    blind = census.dispatcher_report(str(log), recs)
    day = blind["by_day"]["2026-11-03"]
    assert blind["verdict"] == "blind_no_dispatcher_evidence"
    unknown = ("dispatcher_calls_with_gating_loss_min", "dispatcher_calls_with_gating_loss_max",
               "dispatcher_rows_with_gating_loss", "calls_with_a_loss_min", "calls_with_a_loss_max", "rate_min", "rate_max")
    assert [day[k] for k in unknown] == [None] * 7
    assert day["harness_calls_with_gating_timeout"] == 1  # the transcript side is a reading and stays
    fires = tmp_path / "core" / "logs" / "hook-fires"
    fires.mkdir(parents=True)
    (fires / "hook-dispatcher-pre").write_text("", encoding="utf-8")  # the dispatcher's own proof that it ran here
    quiet = census.dispatcher_report(str(log), recs)
    day = quiet["by_day"]["2026-11-03"]
    assert quiet["verdict"] == "quiet_dispatcher_live"
    assert [day[k] for k in unknown] == [0, 0, 0, 1, 1, 0.5, 0.5]


def test_the_census_reads_parallel_calls_of_one_second_as_an_interval_not_a_point(census):
    recs = [census._syn("2026-11-03T09:00:0%d.000Z" % i, "hook_success", "PreToolUse:Bash", 300, None, None, "t%d" % i) for i in range(5)]
    rows = [row("timeout", command="bash $D/core/scripts/gate-%s.sh" % n, ts="2026-11-03T10:00:00", sid="a") for n in "abc"]
    day = census.analyze_dispatcher(rows, recs)["by_day"]["2026-11-03"]
    # three gates expired inside one second of one session and the rows have no pid: one call or three, they cannot say which
    assert (day["dispatcher_calls_with_gating_loss_min"], day["dispatcher_calls_with_gating_loss_max"]) == (1, 3)
    assert day["dispatcher_rows_with_gating_loss"] == 3
    assert (day["calls_with_a_loss_min"], day["calls_with_a_loss_max"], day["rate_min"], day["rate_max"]) == (1, 3, 0.2, 0.6)
    assert hdl.summarize(rows)["calls_that_lost_a_gating_hook"] == 1  # this module's count is the minimum, as its docstring says


def _eight_clean_pretooluse_calls(census):
    return [census._syn("2026-11-05T07:00:0%d.000Z" % i, "hook_success", "PreToolUse:Bash", 300, None, None, "t%d" % i)
            for i in range(8)]


def test_the_census_reads_rows_with_a_pid_as_a_count_and_rows_without_one_as_an_interval(census):
    at = "2026-11-05T08:00:00"
    rows = [row(command="bash $D/core/scripts/gate-%s.sh" % n, ts=at, pid=100) for n in "abc"]  # call A: three hooks gave no verdict
    rows += [row(ts=at, pid=200),                              # call B: the same session in the same second
             row(ts="2026-11-05T08:00:09", pid=100),           # call C: the pid again nine seconds on
             row(ts=at), row(ts=at),                           # two rows with no pid, one key by the old rule
             row(ts=at, pid=100, event="post")]                # a post event: no gate
    a = census.analyze_dispatcher(rows, _eight_clean_pretooluse_calls(census))
    day = a["by_day"]["2026-11-05"]
    # by hand: pid calls A, B, C = 3; the two pid-less rows are 1 call at the least and 2 at the most; 7 gating rows in all
    assert (day["dispatcher_calls_with_gating_loss_min"], day["dispatcher_calls_with_gating_loss_max"],
            day["dispatcher_rows_with_gating_loss"]) == (4, 5, 7)
    assert (day["calls_with_a_loss_min"], day["calls_with_a_loss_max"], day["rate_min"], day["rate_max"]) == (4, 5, 0.5, 0.625)
    assert (a["rows"], a["calls_that_wrote_a_row"]) == (8, 5)  # the post call is a fifth: it wrote a row too
    assert a["keyed_by"] == {"pid": {"rows": 6, "calls": 4}, "no-pid": {"rows": 2, "calls": 1}}


def test_the_census_reads_the_rate_as_one_number_where_every_row_has_a_pid_and_no_timeout_was_recorded_by_the_harness(census):
    at = "2026-11-05T08:00:00"
    rows = [row(command="bash $D/core/scripts/gate-%s.sh" % n, ts=at, pid=100) for n in "abc"] + [row(ts=at, pid=200)]
    day = census.analyze_dispatcher(rows, _eight_clean_pretooluse_calls(census))["by_day"]["2026-11-05"]
    # four rows, two calls: however many hooks a call lost, it is one call
    assert (day["dispatcher_calls_with_gating_loss_min"], day["dispatcher_calls_with_gating_loss_max"]) == (2, 2)
    assert day["dispatcher_rows_with_gating_loss"] == 4
    assert (day["rate_min"], day["rate_max"]) == (0.25, 0.25)


def test_the_census_known_answer_control_for_the_dispatcher_side_passes(census):
    assert census.dispatcher_check() is True


# --------------------------------------------------------------------------- the census reads the launch ledger ( U8b)
#
# The ledger is the dispatcher's own count of the children each call started (hook_dispatch._count_launch), the denominator the anomaly
# log lacks. The census carries its own copy of the reader, because it runs from stdin on a host with no checkout to import from, so the
# copy is held to the framework reader here. Tests that need U8's reader or writer skip on a tree that does not have them yet.

needs_the_ledger_reader = pytest.mark.skipif(
    not hasattr(hdl, "read_launches"), reason="this tree's hook_dispatch_log has no launch-ledger reader yet (g-115-13874 U8)")
needs_the_ledger_writer = pytest.mark.skipif(
    not hasattr(hd, "_count_launch") or not hasattr(time, "tzset"),
    reason="this tree's hook_dispatch does not write the launch ledger yet (g-115-13874 U8), or this host cannot move the process clock")

# One live ledger as U8 read it (one box, one day: world audit-reports//u8-launch-ledger-20261110, data/widths-vs-registry.txt).
# The names are the ledger's and the sizes are its call counts: 129 PreToolUse calls that started 2,248 children, 99 of them Bash calls of 19.
LIVE_SHAPE = {"pre.19.Bash": 99, "pre.13.Edit": 25, "pre.3.Read": 2, "pre.12.Write": 3,
              "post.7.Bash": 97, "post.9.Edit": 26, "post.5.Read": 2, "post.9.Write": 3}
# The rig ids are slugs, so that `-k` can select one. Each reads: live-shape = the ledger above; one-tool-two-widths-three-days-and-a-gap =
# Bash at widths 19 and 13 over 11-09, 11-10 and 11-12; call-with-no-child-and-an-empty-file = a width of 0 and a zero-length file;
# names-the-ledger-does-not-write = seven names no writer produces, beside one it does; tool-name-of-80-and-81-characters = the cut;
# names-that-parse-though-the-writer-would-not-write-them = leading zero, a space, a long mcp name; entries-beside-the-day-folders = a file
# and four folders that are not days; a-day-that-is-a-file = a day entry that cannot be listed; an-empty-day-folder = a day with no file.
LEDGER_RIGS = {
    "live-shape": {"2026-11-10": LIVE_SHAPE},
    "one-tool-two-widths-three-days-and-a-gap": {"2026-11-09": {"pre.19.Bash": 10, "post.7.Bash": 10},
                                                 "2026-11-10": {"pre.19.Bash": 40, "pre.13.Bash": 20},
                                                 "2026-11-12": {"pre.19.Bash": 3}},
    "call-with-no-child-and-an-empty-file": {"2026-11-10": {"pre.0.Glob": 4, "pre.5.Grep": 0}},
    "names-the-ledger-does-not-write": {"2026-11-10": {"pre.19.Bash.old": 3, "pre.19.": 3, "pre..Bash": 3, "pre.12345.Bash": 3,
                                                       "PRE.1.Bash": 3, "stop.1.Bash": 3, "notes": 3, "pre.1.Bash": 1}},
    "tool-name-of-80-and-81-characters": {"2026-11-10": {"pre.1." + "T" * 80: 2, "pre.1." + "T" * 81: 2}},
    "names-that-parse-though-the-writer-would-not-write-them": {"2026-11-10": {"pre.01.Bash": 5, "pre.1.Bash": 7, "pre.1.my tool": 2,
                                                                                "pre.3.mcp__srv__tool-x": 4}},
    "entries-beside-the-day-folders": {"2026-11-10": {"pre.1.Bash": 1}, "README": "file", "2026-11-1": {"pre.1.Bash": 1},
                                       "20261110": {"pre.1.Bash": 1}, "2026-11-10.bak": {"pre.1.Bash": 1}},
    "a-day-that-is-a-file": {"2026-11-10": {"pre.1.Bash": 1}, "2026-11-11": "file"},
    "an-empty-day-folder": {"2026-11-10": {}, "2026-11-11": {"pre.1.Bash": 1}},
}


def _ledger(root, spec):
    """Write a launch ledger under <root>/core/logs/hook-launches: {day: {file name: its size in bytes}}, a day given as "file" is a plain file."""
    base = Path(root) / "core" / "logs" / "hook-launches"
    base.mkdir(parents=True, exist_ok=True)
    for day, files in spec.items():
        if files == "file":
            (base / day).write_bytes(b"x")
            continue
        (base / day).mkdir(parents=True, exist_ok=True)
        for name, size in files.items():
            (base / day / name).write_bytes(b"." * size)
    return base


def _as_the_framework_reports(table):
    """The census reader keeps one table per (day, event, tool); the framework reader reports sums of it. Sum the census's table into
    the framework's shapes, so the two are compared for equality over everything the framework reports and not by spot checks."""
    by_day, by_event = {}, {}
    for day, events in table["by_day_tool"].items():
        for event, tools in events.items():
            per_day = by_day.setdefault(day, {}).setdefault(event, {"calls": 0, "children_started": 0})
            per_event = by_event.setdefault(event, {"calls": 0, "children_started": 0, "by_tool": {}})
            for tool, t in tools.items():
                per_tool = per_event["by_tool"].setdefault(tool, {"calls": 0, "children_started": 0, "widths": {}})
                for bucket in (per_day, per_event, per_tool):
                    bucket["calls"] += t["calls"]
                    bucket["children_started"] += t["children_started"]
                for width, calls in t["widths"].items():
                    per_tool["widths"][width] = per_tool["widths"].get(width, 0) + calls
    return {"status": table["status"], "days": table["days"], "files": table["files"], "unparsed": table["unparsed"],
            "by_day": by_day, "by_event": by_event}


def test_the_census_and_this_module_name_the_same_two_events(census):
    assert census.LAUNCH_EVENTS == hdl.EVENTS == ("pre", "post")


@needs_the_ledger_reader
@pytest.mark.parametrize("rig", sorted(LEDGER_RIGS))
def test_the_census_copy_of_the_ledger_reader_agrees_with_the_framework_one(census, tmp_path, rig):
    """Both readers run over one rig on disk. The census copy reports more than the framework (a table per tool and day, `parent_listed`,
    no `since`), so the comparison is over everything the framework reports. Every rig holds something to read, because two empty readings
    agree; the first is the shape U8 recorded from a live ledger. Nothing was repaired here: the copy was written beside the reader."""
    base = _ledger(tmp_path, LEDGER_RIGS[rig])
    framework = hdl.read_launches(str(tmp_path))
    assert framework["status"] == "ok" and framework["files"] + framework["unparsed"] > 0
    assert _as_the_framework_reports(census.read_launch_ledger(str(base))) == {
        k: framework[k] for k in ("status", "days", "files", "unparsed", "by_day", "by_event")}


@needs_the_ledger_reader
def test_the_census_and_the_framework_agree_that_a_missing_ledger_is_absent_and_a_ledger_that_is_a_file_is_unreadable(census, tmp_path):
    (tmp_path / "core" / "logs").mkdir(parents=True)
    ledger = tmp_path / "core" / "logs" / "hook-launches"
    assert hdl.read_launches(str(tmp_path))["status"] == census.read_launch_ledger(str(ledger))["status"] == "absent"
    ledger.write_bytes(b"x")
    assert hdl.read_launches(str(tmp_path))["status"] == census.read_launch_ledger(str(ledger))["status"] == "unreadable"


@needs_the_ledger_reader
def test_the_census_keeps_a_timeout_row_with_no_ts_where_the_framework_summary_leaves_it_out_of_every_day(census, tmp_path):
    """The one place the two count differently, on purpose. hook_dispatch_log.summarize builds gating_timeouts_by_day from rows that have a
    ts, so a timeout row without one is in its `rows` and in no day. The census files it under the day `unknown`: a timeout with no day is
    still a timeout, and a table that leaves it out reads lower than the log. Every other number agrees."""
    rows = [row(ts="2026-11-10T10:00:00"), row(ts="2026-11-10T10:00:01"), dict(row(), ts=None), row(event="post"), row(kind="spawn")]
    base = _ledger(tmp_path, {"2026-11-10": {"pre.1.Bash": 3}})
    days = census.launch_report(str(base), rows)["days"]
    assert dict(hdl.summarize(rows)["gating_timeouts_by_day"]) == {"2026-11-10": 2}
    assert {day: d["gating_timeouts"] for day, d in days.items()} == {"2026-11-10": 2, "unknown": 1}


def test_the_census_pairs_each_days_gating_timeouts_with_the_calls_and_children_the_dispatcher_counted(census, tmp_path):
    base = _ledger(tmp_path, {"2026-11-09": {"pre.19.Bash": 10}, "2026-11-10": LIVE_SHAPE,
                              "2026-11-11": {"pre.19.Bash": 3, "pre.13.Bash": 2}})
    rows = [row(ts="2026-11-08T08:00:00", pid=1), row(ts="2026-11-09T09:00:00", pid=2),
            row(ts="2026-11-10T10:00:00", pid=3), row(ts="2026-11-10T10:00:05", pid=4),
            row(event="post", ts="2026-11-10T10:00:06", pid=3), row(kind="spawn", ts="2026-11-10T10:00:07", pid=5)]
    report = census.launch_report(str(base), rows)
    # By hand. 11-10 is U8's live day: 129 calls, 2,248 children, 99 Bash calls of 19 = 1,881. Its two gating timeouts are the two pre rows of
    # kind timeout (the post row and the spawn row are not), so the rate is 2/2248 children and not 2/129 calls. 11-09: 10 x 19 = 190 children,
    # one timeout. 11-11: 3 x 19 + 2 x 13 = 83. 11-08 has a row and no folder. The first and the last folder are edges, so 11-10 is the one whole day.
    none = dict.fromkeys(("pre_calls", "pre_children_started", "pre_bash_calls", "pre_bash_children_started", "pre_bash_widths"))
    assert report["status"] == "ok" and (report["files"], report["unparsed"]) == (11, 0)  # 1 + 8 + 2 files over the three days
    assert list(report["days"]) == ["2026-11-08", "2026-11-09", "2026-11-10", "2026-11-11"]
    assert report["days"]["2026-11-08"] == dict(none, gating_timeouts=1, gating_timeout_rate=None)
    assert report["days"]["2026-11-09"] == {"pre_calls": 10, "pre_children_started": 190, "pre_bash_calls": 10,
                                            "pre_bash_children_started": 190, "pre_bash_widths": {"19": 10},
                                            "gating_timeouts": 1, "gating_timeout_rate": 0.00526}
    assert report["days"]["2026-11-10"] == {"pre_calls": 129, "pre_children_started": 2248, "pre_bash_calls": 99,
                                            "pre_bash_children_started": 1881, "pre_bash_widths": {"19": 99},
                                            "gating_timeouts": 2, "gating_timeout_rate": 0.00089}
    assert report["days"]["2026-11-11"] == {"pre_calls": 5, "pre_children_started": 83, "pre_bash_calls": 5,
                                            "pre_bash_children_started": 83, "pre_bash_widths": {"13": 2, "19": 3},
                                            "gating_timeouts": 0, "gating_timeout_rate": 0.0}
    assert report["edge_days"] == ["2026-11-09", "2026-11-11"]
    assert report["whole_days"] == {"n": 1, "days": ["2026-11-10"], "pre_children_started": 2248, "gating_timeouts": 2,
                                    "gating_timeout_rate": 0.00089}
    assert "local date" in report["day_axis"] and report["rate_is"] == "gating_timeouts / pre_children_started"


def test_the_census_prints_no_whole_day_where_the_ledger_has_fewer_than_three_folders(census, tmp_path):
    rows = [row(ts="2026-11-10T10:00:00", pid=1)]
    for days in ({"2026-11-10": {"pre.19.Bash": 4}}, {"2026-11-10": {"pre.19.Bash": 4}, "2026-11-11": {"pre.19.Bash": 4}}):
        report = census.launch_report(str(_ledger(tmp_path / str(len(days)), days)), rows)
        # no whole day is no reading: a pooled 0 timeouts over 0 children would read as a clean day
        assert report["whole_days"] == {"n": 0, "days": [], "pre_children_started": None, "gating_timeouts": None,
                                        "gating_timeout_rate": None}
        assert report["edge_days"] == sorted(days)


def test_the_census_known_answer_control_for_the_launch_ledger_passes(census, monkeypatch):
    assert census.ledger_check() is True
    assert census.instrument_check() is True
    monkeypatch.setattr(census, "ledger_check", lambda: False)
    assert census.instrument_check() is False  # the census prints INSTRUMENT_OK=1 only while this control passes


def _run_census(census, *args):
    """Run the census as the desktop route runs it (a script, arguments after it) and return its JSON, the trailer checked."""
    proc = subprocess.run([sys.executable, "-I", "-B", census.__file__, *args], capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0 and proc.stderr == "", proc.stderr[-400:]
    body, _, trailer = proc.stdout.partition("\nINSTRUMENT_OK=")
    assert trailer.startswith("1\n"), "the census's own known-answer controls did not pass"
    doc = json.loads(body)
    for part in ("scan", "scan_subagents"):
        doc.get(part, {}).pop("scan_seconds", None)  # wall time: the one field two runs of the same census never share
    return doc


def _census_rig(root, rows=None, sentinel=False, ledger=None):
    """A checkout's core/logs as the census reads it: an empty projects directory, optionally the dispatcher's log, its sentinel and a ledger."""
    root = Path(root)
    (root / "projects").mkdir(parents=True)
    logs = root / "core" / "logs"
    (logs / "hook-fires").mkdir(parents=True)
    if sentinel:
        (logs / "hook-fires" / "hook-dispatcher-pre").write_bytes(b"")
    if rows is not None:
        write_rows(logs / "hook-dispatcher.jsonl", rows)
    if ledger is not None:
        _ledger(root, ledger)
    return (["--only=scan", str(root / "projects")], "--dispatcher-log=" + str(logs / "hook-dispatcher.jsonl"),
            "--launch-ledger=" + str(logs / "hook-launches"))


def test_the_census_adds_a_launches_section_only_when_asked_for_the_ledger_and_changes_nothing_else(census, tmp_path):
    rows = [row(ts="2026-11-09T09:00:00", pid=1), row(ts="2026-11-10T10:00:00", pid=2), row(ts="2026-11-10T10:00:05", pid=3),
            row(event="post", ts="2026-11-10T10:00:06", pid=2)]
    args, log, ledger = _census_rig(tmp_path, rows=rows, ledger=LEDGER_RIGS["one-tool-two-widths-three-days-and-a-gap"])
    without = _run_census(census, *args, log)
    with_it = _run_census(census, *args, log, ledger)
    assert "launches" not in without and "launches_error" not in without
    assert {k: v for k, v in with_it.items() if k != "launches"} == without
    # By hand: 11-10 has Bash at 40 calls of 19 and 20 of 13 = 60 calls and 1,020 children; two gating timeouts; 2/1020 = 0.00196
    assert with_it["launches"]["days"]["2026-11-10"] == {
        "pre_calls": 60, "pre_children_started": 1020, "pre_bash_calls": 60, "pre_bash_children_started": 1020,
        "pre_bash_widths": {"13": 20, "19": 40}, "gating_timeouts": 2, "gating_timeout_rate": 0.00196}
    assert [with_it["launches"]["days"][d]["gating_timeouts"] for d in ("2026-11-09", "2026-11-12")] == [1, 0]
    assert with_it["launches"]["whole_days"] == {"n": 1, "days": ["2026-11-10"], "pre_children_started": 1020,
                                                 "gating_timeouts": 2, "gating_timeout_rate": 0.00196}


def test_the_census_prints_no_timeouts_where_the_dispatcher_side_is_blind_and_a_counted_zero_where_it_is_live(census, tmp_path):
    spec = {"2026-11-09": {"pre.19.Bash": 5}, "2026-11-10": {"pre.19.Bash": 5}}
    timeouts = lambda doc: [d["gating_timeouts"] for d in doc["launches"]["days"].values()]  # noqa: E731
    args, log, ledger = _census_rig(tmp_path / "blind", ledger=spec)      # no log and no sentinel: nothing says the dispatcher ran here
    blind = _run_census(census, *args, log, ledger)
    assert blind["dispatcher"]["verdict"] == "blind_no_dispatcher_evidence" and timeouts(blind) == [None, None]
    args, log, ledger = _census_rig(tmp_path / "quiet", sentinel=True, ledger=spec)   # the sentinel says it ran and wrote no row
    quiet = _run_census(census, *args, log, ledger)
    assert quiet["dispatcher"]["verdict"] == "quiet_dispatcher_live" and timeouts(quiet) == [0, 0]
    args, log, ledger = _census_rig(tmp_path / "unasked", sentinel=True, rows=[row(ts="2026-11-10T10:00:00", pid=1)], ledger=spec)
    assert timeouts(_run_census(census, *args, ledger)) == [None, None]   # the log is not read without --dispatcher-log: unknown, not 0
    assert timeouts(_run_census(census, *args, log, ledger)) == [0, 1]


def test_the_census_reads_a_ledger_that_is_not_there_as_no_reading_and_says_whether_the_path_points_into_a_checkout(census, tmp_path):
    args, log, _ = _census_rig(tmp_path, rows=[row(pid=1)])
    ledgers = {"here": tmp_path / "core" / "logs" / "hook-launches", "elsewhere": tmp_path / "no-checkout" / "core" / "logs" / "hook-launches"}
    for ending in ("", os.sep):  # a path typed with a trailing separator still names the directory above it
        here, elsewhere = (_run_census(census, *args, log, "--launch-ledger=" + str(ledgers[k]) + ending)["launches"]
                           for k in ("here", "elsewhere"))
        assert (here["status"], here["parent_listed"]) == ("absent", True)
        assert (elsewhere["status"], elsewhere["parent_listed"]) == ("absent", False)
        assert "days" not in here and "days" not in elsewhere


@needs_the_ledger_writer
def test_the_ledger_day_and_a_log_rows_ts_are_cut_on_the_same_clock(tmp_path, monkeypatch):
    """The census says a ledger day is cut on the clock of a log row's ts, and joins a day's timeouts to that day's calls on it. Put the
    process half a day from UTC, in a zone whose date is not UTC's right now, and let the real writer write both."""
    (tmp_path / "core" / "logs").mkdir(parents=True)
    monkeypatch.setenv("TZ", "UTC-14" if time.gmtime().tm_hour >= 10 else "UTC+12")
    time.tzset()
    try:
        hd._note({"CLAUDE_PROJECT_DIR": str(tmp_path), "MIND_SID": "s-1"}, "pre",
                 [{"command": "bash x.sh", "kind": "timeout", "detail": "5.0s"}], {"tool": "Bash", "n": 2})
        utc_day = time.strftime("%Y-%m-%d", time.gmtime())
    finally:
        monkeypatch.undo()
        time.tzset()
    logged = json.loads((tmp_path / "core" / "logs" / "hook-dispatcher.jsonl").read_text(encoding="utf-8"))
    days = os.listdir(tmp_path / "core" / "logs" / "hook-launches")
    assert days == [logged["ts"][:10]]
    assert days != [utc_day]  # the zone was chosen so that the two dates differ, or this test could not tell the clocks apart
