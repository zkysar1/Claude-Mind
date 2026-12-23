"""Tests for board-window.py (the completion report's board activity)."""

import importlib.util
import json
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "board-window.py"
WRAPPER = ROOT / "core" / "scripts" / "board-window.sh"
SKILL = ROOT / ".claude" / "skills" / "agent-completion-report" / "SKILL.md"

spec = importlib.util.spec_from_file_location("board_window", SCRIPT)
bw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bw)


def msg(i, ts, text="t"):
    return {"id": "m%d" % i, "timestamp": ts, "author": "a", "type": "status",
            "text": text, "extra": "x"}


def jsonl(msgs):
    return "".join(json.dumps(m) + "\n" for m in msgs)


def fake_run(replies, calls=None):
    """replies: {channel: reply or {"window": reply, "control": reply}}.
    A reply is a (rc, out, err) tuple or a list of messages."""
    def run(cmd):
        if calls is not None:
            calls.append(cmd)
        ch = cmd[cmd.index("--channel") + 1]
        val = replies.get(ch, [])
        if isinstance(val, dict):
            val = val["control" if "--last" in cmd else "window"]
        if isinstance(val, tuple):
            return val
        return 0, jsonl(val), ""
    return run


def test_normalize_since_shapes():
    assert bw.normalize_since(None) is None
    assert bw.normalize_since("null") is None
    assert bw.normalize_since("2026-12-01") == "2026-12-01T00:00:00"
    assert bw.normalize_since("2026-12-01T05:06:07") == "2026-12-01T05:06:07"
    assert bw.normalize_since("2026-12-01T05:06:07.123Z") == "2026-12-01T05:06:07"
    assert bw.normalize_since("2026-12-01T05:06:07+02:00") == "2026-12-01T03:06:07"


def test_unparseable_since_reads_nothing():
    calls = []
    out = bw.activity("yesterday", run=fake_run({}, calls))
    assert calls == []
    assert out["channels"] == {}
    assert "unparseable" in out["errors"][0]


def test_since_passed_as_absolute_timestamp():
    calls = []
    bw.activity("2026-12-01T05:06:07Z", channels=("general",),
                run=fake_run({"general": [msg(1, "2026-12-02T00:00:00")]}, calls))
    assert calls[0][-3:] == ["--since", "2026-12-01T05:06:07", "--json"]


def test_lifetime_has_no_since_and_no_control():
    calls = []
    out = bw.activity(None, channels=("general",), run=fake_run({"general": []}, calls))
    assert all("--since" not in c for c in calls)
    assert len(calls) == 1
    assert "control" not in out["channels"]["general"]


def test_cap_keeps_newest_oldest_first_and_counts_rest():
    msgs = [msg(i, "2026-12-02T00:00:%02d" % i) for i in range(15)]
    msgs.reverse()  # store order must not matter
    out = bw.activity("2026-12-01", channels=("findings",), run=fake_run({"findings": msgs}))
    ch = out["channels"]["findings"]
    assert ch["total"] == 15 and ch["earlier"] == 5
    assert [m["id"] for m in ch["shown"]] == ["m%d" % i for i in range(5, 15)]
    assert "extra" not in ch["shown"][0]
    assert out["messages"] == 15


def test_bad_line_counted_not_dropped_to_zero():
    reply = (0, '{"id": "m1", "timestamp": "2026-12-02T00:00:00"}\n{broken\n', "")
    out = bw.activity("2026-12-01", channels=("general",), run=fake_run({"general": reply}))
    ch = out["channels"]["general"]
    assert ch["total"] == 1 and ch["bad_lines"] == 1


def test_absent_channel():
    reply = (0, "Channel 'decisions' is empty or does not exist.", "")
    out = bw.activity("2026-12-01", channels=("decisions",), run=fake_run({"decisions": reply}))
    assert out["channels"]["decisions"] == {"status": "absent"}
    assert out["errors"] == []


def test_unreadable_channel_reported_others_still_read():
    replies = {"general": (1, "", "daemon down\n"),
               "findings": [msg(1, "2026-12-02T00:00:00")]}
    out = bw.activity("2026-12-01", channels=("general", "findings"), run=fake_run(replies))
    assert out["channels"]["general"]["status"] == "unreadable"
    assert "daemon down" in out["errors"][0]
    assert out["channels"]["findings"]["total"] == 1


def test_zero_with_newest_before_window_is_real():
    replies = {"coordination": {"window": [], "control": [msg(1, "2026-11-01T00:00:00")]}}
    out = bw.activity("2026-12-01", channels=("coordination",), run=fake_run(replies))
    ctl = out["channels"]["coordination"]["control"]
    assert ctl == {"newest": "2026-11-01T00:00:00", "window_empty": True}
    assert out["errors"] == []


def test_zero_contradicted_by_control_is_an_error():
    replies = {"coordination": {"window": [], "control": [msg(1, "2026-12-05T00:00:00")]}}
    out = bw.activity("2026-12-01", channels=("coordination",), run=fake_run(replies))
    assert out["channels"]["coordination"]["control"]["window_empty"] is False
    assert "inside the window" in out["errors"][0]


def test_control_read_failure_reported():
    replies = {"general": {"window": [], "control": (1, "", "x")}}
    out = bw.activity("2026-12-01", channels=("general",), run=fake_run(replies))
    assert "control read failed" in out["errors"][0]


def test_main_prints_one_json_line_and_exits_0(capsys, monkeypatch):
    monkeypatch.setattr(bw, "default_run", fake_run({}))
    assert bw.main(["--since", "2026-12-01", "--channels", "general"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["channels"]["general"]["total"] == 0


def test_wrapper_executable_and_skill_uses_it():
    assert WRAPPER.stat().st_mode & 0o111
    r = subprocess.run([BASH, "-n", WRAPPER.as_posix()], capture_output=True)
    assert r.returncode == 0
    text = SKILL.read_text(encoding="utf-8")
    step = text[text.index("10. Message board activity"):text.index("11. System Health Metrics")]
    assert "board-window.sh" in step
    assert "ceil(" not in step
