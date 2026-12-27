"""Tests for boost-sparks-consume.py (aspirations-spark Program-Alignment Response, LLM-reduction item 366).

Every case runs against a scripted stand-in for wm-read.sh / wm-ages.sh / wm-set.sh;
nothing touches live working memory or starts a daemon.
"""

import importlib.util
import json
import os
import stat
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "boost-sparks-consume.py"
WRAPPER = ROOT / "core" / "scripts" / "boost-sparks-consume.sh"
SKILL = ROOT / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"
HANDLER = ROOT / "core" / "config" / "spark-handlers" / "program-alignment-boost.md"

_spec = importlib.util.spec_from_file_location("boost_sparks_consume", SCRIPT)
bsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bsc)


def ages(count):
    return json.dumps({"boost_generative_sparks": {"minutes_since_update": 3, "minutes_since_access": None,
                                                   "update_count": count, "item_count": None},
                       "program_misalignment_streak": {"update_count": 40}})


class FakeRuntime:
    """Each wrapper answers from its own queue of (rc, stdout, stderr); an empty queue
    repeats the last answer."""

    def __init__(self, reads, ages_out=None, sets=None):
        self.q = {"wm-read.sh": list(reads),
                  "wm-ages.sh": list(ages_out or [(0, ages(7), "")]),
                  "wm-set.sh": list(sets or [(0, '{"ok": true}', "")])}
        self.calls = []

    def __call__(self, cmd, stdin=None):
        joined = " ".join(cmd)
        self.calls.append((joined, stdin))
        for name, queue in self.q.items():
            if name in joined:
                return queue.pop(0) if len(queue) > 1 else queue[0]
        raise AssertionError("unexpected command " + joined)

    def named(self, name):
        return [(c, s) for c, s in self.calls if name in c]


def run(rt, capsys):
    rc = bsc.main([], run=rt)
    out, err = capsys.readouterr()
    return rc, out, err


def ok(text):
    return (0, text + "\n", "")


@pytest.mark.parametrize("value", ["true", '"true"', '"True"'])
def test_set_flag_is_cleared_with_the_bool_and_reported_consumed(value, capsys):
    rt = FakeRuntime([ok(value)])
    rc, out, err = run(rt, capsys)
    assert rc == 0 and err == ""
    assert out == "BOOST: consumed - read core/config/spark-handlers/program-alignment-boost.md\n"
    (cmd, stdin), = rt.named("wm-set.sh")
    assert "wm-set.sh boost_generative_sparks --expect-update-count 7" in cmd
    assert stdin == "false"                  # the JSON bool, never the string '"false"'
    assert all("--json" in c for c, _ in rt.named("wm-read.sh"))
    # the counter is read before the value the clear is conditioned on
    order = [c.split("core/scripts/")[1].split()[0] for c, _ in rt.calls]
    assert order == ["wm-read.sh", "wm-ages.sh", "wm-read.sh", "wm-set.sh"]


@pytest.mark.parametrize("value", ["false", "null", '"false"'])
def test_unset_flag_is_reported_and_nothing_is_written(value, capsys):
    rt = FakeRuntime([ok(value)])
    rc, out, err = run(rt, capsys)
    assert (rc, out, err) == (0, "BOOST: not set\n", "")
    assert rt.named("wm-set.sh") == [] and rt.named("wm-ages.sh") == []


@pytest.mark.parametrize("answer,why", [
    ((1, "", "daemon down"), "daemon down"),
    ((0, "{}\n", ""), "neither a bool nor null"),       # working memory missing or unreadable
    ((0, "\n", ""), "not JSON"),
    ((0, "True\n", ""), "not JSON"),                    # the bare (non --json) read's shape
    ((0, "3\n", ""), "neither a bool nor null"),
])
def test_unreadable_flag_exits_1_and_never_says_not_set(answer, why, capsys):
    rt = FakeRuntime([answer])
    rc, out, err = run(rt, capsys)
    assert rc == 1 and out == ""
    assert err.startswith("BOOST: unknown - ") and why in err and "left as it was" in err
    assert rt.named("wm-set.sh") == []


def test_unreadable_counter_leaves_the_flag(capsys):
    for ages_answer in [(1, "", "daemon down"), (0, "not json", ""), (0, "[]", ""),
                        (0, json.dumps({"boost_generative_sparks": {"update_count": "7"}}), "")]:
        rt = FakeRuntime([ok("true")], ages_out=[ages_answer])
        rc, out, err = run(rt, capsys)
        assert rc == 1 and out == "" and "BOOST: unknown" in err
        assert rt.named("wm-set.sh") == []


def test_no_slot_in_the_age_report_compares_against_zero(capsys):
    rt = FakeRuntime([ok("true")], ages_out=[(0, json.dumps({"other": {"update_count": 4}}), "")])
    rc, out, _ = run(rt, capsys)
    assert rc == 0 and out.startswith("BOOST: consumed")
    assert "--expect-update-count 0" in rt.named("wm-set.sh")[0][0]


def test_writer_landing_between_read_and_clear_is_not_overwritten_blind(capsys):
    # The slot is rewritten after the counter was read: wm-set refuses (rc 9) with nothing
    # written, and the next round reads the new counter before clearing.
    rt = FakeRuntime([ok("true")], ages_out=[(0, ages(7), ""), (0, ages(8), "")],
                     sets=[(9, "", '{"error": "stale_write"}'), (0, "", "")])
    rc, out, _ = run(rt, capsys)
    assert rc == 0 and out.startswith("BOOST: consumed")
    tokens = [c.split("--expect-update-count ")[1] for c, _ in rt.named("wm-set.sh")]
    assert tokens == ["7", "8"]


def test_another_consumer_clearing_first_means_this_spark_does_not_fire(capsys):
    rt = FakeRuntime([ok("true"), ok("true"), ok("false")], ages_out=[(0, ages(7), ""), (0, ages(8), "")],
                     sets=[(9, "", '{"error": "stale_write"}')])
    rc, out, err = run(rt, capsys)
    assert (rc, out, err) == (0, "BOOST: not set\n", "")
    assert len(rt.named("wm-set.sh")) == 1


def test_flag_cleared_between_first_read_and_counter_is_not_set(capsys):
    rt = FakeRuntime([ok("true"), ok("false")])
    rc, out, _ = run(rt, capsys)
    assert (rc, out) == (0, "BOOST: not set\n") and rt.named("wm-set.sh") == []


def test_three_stale_clears_in_a_row_exit_1(capsys):
    rt = FakeRuntime([ok("true")], sets=[(9, "", '{"error": "stale_write"}')])
    rc, out, err = run(rt, capsys)
    assert rc == 1 and out == "" and "3 clears in a row" in err
    assert len(rt.named("wm-set.sh")) == 3


def test_failed_clear_exits_1_without_retrying(capsys):
    rt = FakeRuntime([ok("true")], sets=[(1, "", "daemon down")])
    rc, out, err = run(rt, capsys)
    assert rc == 1 and out == "" and "clear failed" in err and "daemon down" in err
    assert len(rt.named("wm-set.sh")) == 1


def test_second_read_failing_exits_1(capsys):
    rt = FakeRuntime([ok("true"), (1, "", "daemon down")])
    rc, out, err = run(rt, capsys)
    assert rc == 1 and out == "" and "daemon down" in err and rt.named("wm-set.sh") == []


@pytest.mark.parametrize("value,line", [("true", "BOOST: set (not cleared)\n"),
                                        ('"true"', "BOOST: set (not cleared)\n"),
                                        ("null", "BOOST: not set\n"),
                                        ("false", "BOOST: not set\n")])
def test_peek_reports_the_flag_and_never_clears_it(value, line, capsys):
    """--peek (item 483, spark-open.sh --boost at Step 0.5): one read, no counter read,
    no write, so the flag is still there for the consume call just before the handler."""
    rt = FakeRuntime([ok(value)])
    rc = bsc.main(["--peek"], run=rt)
    out, err = capsys.readouterr()
    assert (rc, out, err) == (0, line, "")
    assert [c.split("core/scripts/")[1].split()[0] for c, _ in rt.calls] == ["wm-read.sh"]
    assert rt.named("wm-set.sh") == [] and rt.named("wm-ages.sh") == []


@pytest.mark.parametrize("answer,why", [((1, "", "daemon down"), "daemon down"),
                                        ((0, "{}\n", ""), "neither a bool nor null"),
                                        ((0, "True\n", ""), "not JSON")])
def test_peek_that_cannot_tell_exits_1_and_never_says_not_set(answer, why, capsys):
    rt = FakeRuntime([answer])
    rc = bsc.main(["--peek"], run=rt)
    out, err = capsys.readouterr()
    assert rc == 1 and out == "" and err.startswith("BOOST: unknown - ") and why in err
    assert rt.named("wm-set.sh") == []


def test_unknown_flag_is_refused():
    with pytest.raises(SystemExit) as exc:
        bsc.main(["--dry-run"], run=FakeRuntime([ok("true")]))
    assert exc.value.code == 2


def test_wrapper_follows_the_repo_pattern():
    text = WRAPPER.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/boost-sparks-consume.py" "$@"'):
        assert line in text.splitlines()
    if os.name != "nt":
        assert os.stat(WRAPPER).st_mode & stat.S_IXUSR
        assert not os.stat(SCRIPT).st_mode & stat.S_IXUSR


def test_spark_skill_calls_the_consumer_and_no_longer_reads_or_clears_by_hand():
    text = SKILL.read_text(encoding="utf-8")
    assert "Bash: boost-sparks-consume.sh" in text
    assert "wm-read.sh boost_generative_sparks" not in text
    assert "wm-set.sh boost_generative_sparks" not in text
    body = HANDLER.read_text(encoding="utf-8")
    for kept in ("Ask sq-007:", "spark-questions-increment.sh sq-007 times_asked",
                 "spark-questions-increment.sh sq-007 sparks_generated",
                 "Invoke /create-aspiration from-self --plan",
                 '--tags "program-alignment,spark,sq-007"'):
        assert kept in body, kept
