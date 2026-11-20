"""held_unit_facts: after a compaction, a session that has held one goal for hours, through several compactions,
with the goal record unchanged since its claim, is told those numbers (alpha@cc-14, 2026-11-19).

Measured 2026-11-19 on a worker Body with a 131k context: it held one goal for 8.4 h through 7 compactions and read
its 72.8 KB record again after each one; it never reached the goal's first measurement. Each compaction erased the
session's own count, so only a hook that runs after the compaction can give it back.

BEHAVIOURAL tests run main() hermetically: a tmp session folder, a fixed --now, and --query-cmd standing in for the
goal store. The STATIC test pins the call's place in sessionstart-orchestrator.sh (inside the source=compact block,
after idle-tick, stdout kept for the model); running the orchestrator itself would spawn the runtime daemon
(see test_context_reads_clear_wiring.py for why that is not done here).

Run: python3 -m pytest core/scripts/tests/test_held_unit_facts.py -q
"""
import json
import os
import shlex
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = TESTS_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import held_unit_facts as huf  # noqa: E402

NOW = datetime(2026, 11, 19, 10, 30, 0)
SID = "0123456789abcdef0123456789abcdef"
TRIAL_HOST = "trial-host-a"


@pytest.fixture(autouse=True)
def _trial_file(tmp_path, monkeypatch):
    """Point the module at a tmp trial-hosts file, never the live world's."""
    f = tmp_path / "trial-hosts.txt"
    f.write_text("# trial hosts\ntrial-host-a\ntrial-host-b  # second\n\n", encoding="utf-8")
    monkeypatch.setenv(huf.TRIAL_HOSTS_ENV, str(f))
    return f


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def _epoch(t: datetime) -> float:
    return t.replace(tzinfo=timezone.utc).timestamp()


def _session(tmp_path, *, last_claim_ago_h=8.0, stamps_ago_h=(7.5, 6.5, 5.0, 3.0, 2.0, 0.5, 8.5)):
    """A session folder: body-claims last written `last_claim_ago_h` ago, and compactions.log holding one line
    per entry of `stamps_ago_h` (8.5 h is BEFORE an 8 h-old claim, so it must not count)."""
    sd = tmp_path / "session"
    sd.mkdir()
    claims = sd / "body-claims"
    claims.write_text("g-1-1\n", encoding="utf-8")
    t = _epoch(NOW - timedelta(hours=last_claim_ago_h))
    os.utime(claims, (t, t))
    (sd / "compactions.log").write_text(
        "".join(_iso(NOW - timedelta(hours=h)) + "\n" for h in stamps_ago_h), encoding="utf-8")
    return sd


def _goal(*, claimed_ago_h=8.0, modified_after_claim_s=2, size=1000):
    claimed = NOW - timedelta(hours=claimed_ago_h)
    return {"goal_id": "g-1-1", "claimed_at": _iso(claimed),
            "last_modified": _iso(claimed + timedelta(seconds=modified_after_claim_s)),
            "description": "d" * size, "progress_note": "", "outcome_note": None}


def _query(tmp_path, rows, marker=None):
    f = tmp_path / "held.json"
    f.write_text(json.dumps(rows), encoding="utf-8")
    cmd = f"cat {shlex.quote(str(f))}"
    if marker is not None:
        cmd = f"touch {shlex.quote(str(marker))}; " + cmd
    return cmd


def _run(capsys, sd, query_cmd, host=TRIAL_HOST):
    rc = huf.main(["--agent", "a", "--sid", SID, "--session-dir", str(sd), "--now", _iso(NOW),
                   "--query-cmd", query_cmd, "--host", host])
    assert rc == 0
    return capsys.readouterr().out


def test_a_long_untouched_hold_after_three_compactions_gets_its_numbers(tmp_path, capsys):
    sd = _session(tmp_path)
    out = _run(capsys, sd, _query(tmp_path, [_goal()]))
    assert out.startswith("[held-unit] You hold g-1-1, claimed at 2026-11-19T02:30:00Z: 8.0 h ago")
    # six stamps after the claim plus this compaction; the 8.5 h stamp predates the claim
    assert "this is compaction 7 since that claim" in out
    assert "(1.0 KB) has not changed since you claimed it" in out
    assert "release it unstarted with reason kind other" in out
    assert "keep going" in out  # saved work is a reason to keep the goal
    assert f"--goal-field claimed_by_sid {SID}" in out
    assert len((sd / "compactions.log").read_text().split()) == 8  # this compaction was recorded


def test_a_fresh_last_claim_skips_the_store_read(tmp_path, capsys):
    sd = _session(tmp_path, last_claim_ago_h=1.0)
    marker = tmp_path / "queried"
    out = _run(capsys, sd, _query(tmp_path, [_goal()], marker=marker))
    assert out == ""
    assert not marker.exists(), "the store must not be read when the last claim is under 3 h old"
    assert len((sd / "compactions.log").read_text().split()) == 8  # still recorded


def test_positive_control_an_old_last_claim_does_read_the_store(tmp_path, capsys):
    sd = _session(tmp_path)
    marker = tmp_path / "queried"
    _run(capsys, sd, _query(tmp_path, [_goal()], marker=marker))
    assert marker.exists()


def test_a_record_written_since_the_claim_is_work_in_progress(tmp_path, capsys):
    sd = _session(tmp_path)
    assert _run(capsys, sd, _query(tmp_path, [_goal(modified_after_claim_s=7200)])) == ""


def test_under_three_compactions_since_the_claim_says_nothing(tmp_path, capsys):
    sd = _session(tmp_path, stamps_ago_h=(1.0, 9.0))  # one after the claim, plus this one, is two
    assert _run(capsys, sd, _query(tmp_path, [_goal()])) == ""


def test_three_compactions_is_enough(tmp_path, capsys):
    sd = _session(tmp_path, stamps_ago_h=(4.0, 1.0))  # two after the claim, plus this one, is three
    assert "this is compaction 3 since that claim" in _run(capsys, sd, _query(tmp_path, [_goal()]))


def test_a_hold_under_three_hours_says_nothing(tmp_path, capsys):
    sd = _session(tmp_path, stamps_ago_h=(2.4, 2.0, 1.0))
    assert _run(capsys, sd, _query(tmp_path, [_goal(claimed_ago_h=2.5)])) == ""


def test_a_session_that_never_claimed_says_nothing_and_reads_nothing(tmp_path, capsys):
    sd = _session(tmp_path)
    (sd / "body-claims").unlink()
    marker = tmp_path / "queried"
    assert _run(capsys, sd, _query(tmp_path, [_goal()], marker=marker)) == ""
    assert not marker.exists()


def test_no_held_goal_says_nothing(tmp_path, capsys):
    sd = _session(tmp_path)
    assert _run(capsys, sd, _query(tmp_path, [])) == ""


def test_a_failed_or_garbled_store_read_fails_open(tmp_path, capsys):
    sd = _session(tmp_path)
    assert _run(capsys, sd, "echo boom >&2; exit 3") == ""
    assert _run(capsys, sd, "echo not-json") == ""
    assert _run(capsys, sd, "echo '{\"goal_id\": \"g-1-1\"}'") == ""  # an object, not a list


def test_outside_the_trial_hosts_nothing_runs(tmp_path, capsys):
    sd = _session(tmp_path)
    before = (sd / "compactions.log").read_text()
    assert _run(capsys, sd, _query(tmp_path, [_goal()]), host="not-a-trial-host") == ""
    assert (sd / "compactions.log").read_text() == before


def test_the_trial_file_parses_comments_and_blank_lines(_trial_file):
    assert huf._trial_hosts() == ("trial-host-a", "trial-host-b")


def test_a_second_listed_host_runs_too(tmp_path, capsys):
    sd = _session(tmp_path)
    assert "[held-unit]" in _run(capsys, sd, _query(tmp_path, [_goal()]), host="trial-host-b")


def test_an_absent_trial_file_means_every_host_runs(tmp_path, capsys, _trial_file):
    _trial_file.unlink()
    sd = _session(tmp_path)
    assert "[held-unit]" in _run(capsys, sd, _query(tmp_path, [_goal()]), host="any-other-host")


def test_an_unreadable_trial_file_prints_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv(huf.TRIAL_HOSTS_ENV, str(tmp_path))  # a directory: exists, cannot be read as text
    sd = _session(tmp_path)
    assert _run(capsys, sd, _query(tmp_path, [_goal()])) == ""


def test_the_orchestrator_runs_it_after_idle_tick_inside_the_compact_block_with_stdout_kept():
    text = (SCRIPT_DIR / "sessionstart-orchestrator.sh").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    start = code.index('if [ "$SOURCE" = "compact" ]; then')
    end = code.index("\nfi\n", start)
    block = code[start:end]
    assert "held_unit_facts.py" in block, "must run on source=compact only"
    assert block.index("idle-tick.sh") < block.index("held_unit_facts.py")
    i = block.index("held_unit_facts.py")
    call = block[block.rfind("\n", 0, block.rfind("MIND_AGENT=", 0, i)):block.index("|| true", i)]
    assert "2>/dev/null" in call
    assert " >/dev/null" not in call and "&>/dev/null" not in call, "its stdout is for the model"
    assert "timeout " in call, "a hook step must be bounded"
