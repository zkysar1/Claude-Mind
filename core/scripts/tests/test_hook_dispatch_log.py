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
    log.write_text(whole + second[:20], encoding="utf-8")
    rows, bad, off, _ = hdl.read_new(log, 0)
    assert len(rows) == 1 and bad == 0 and off == len(whole.encode())
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(second[20:])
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
    return subprocess.run([BASH, str(SCRIPTS / "hook-dispatcher.sh"), "pre"], input=json.dumps(payload).encode(),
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
    procs = [subprocess.Popen([BASH, str(SCRIPTS / "hook-dispatcher.sh"), "pre"], stdin=subprocess.PIPE,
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
