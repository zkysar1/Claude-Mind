"""The loop-stall notice (): the fence's PAUSE warning reaches the model before its STOP rung fires.

THE DEFECT, MEASURED (2026-09-26, a live reducer): ten consecutive turn-ends took stop-hook Gate 2.6's ALLOW on a registered
sleep, the fence's stop rung fired at the tenth, and nothing in between told the agent anything. The ALLOW path exits without
a payload, so the pause rung's text was computed and discarded; no turn carried a LOOP-STALL notice or the CTX sensor line.

THE FIX under test: Gate 2.6 runs the fence with FENCE_ALLOW_PATH=1; at the pause rung the fence LEAVES the text as
`session/loop-stall-notice` (loop_stall_notice.py) and the PostToolUse stop-signal relay hands it to the model once, at the
next tool call. The prompt-time hooks were measured and cannot carry it (core/config/rationale/loop-stall-notice-relay.md).

What each section pins, because any one alone proves little:

  * MODULE     render / write / take: the text, the schema, delivered ONCE, only to the session whose turn-ends it counted,
               and dropped (never delivered) when old, obsolete, unreadable or unclaimable.
  * WRAPPER    loop-exhaustion-fence.sh in both modes, driven as a process: the ALLOW mode leaves the notice, the
               BLOCK-path call is unchanged (same stdout, same rc, writes nothing), and a hold touches nothing.
  * HOOK       the REAL stop hook on a seeded root: Gate 2.6 leaves the notice at the pause rung and the ALLOW/BLOCK decision
               is identical with and without a fired fence (verification outcome 2). The BLOCK path writes no notice.
  * DELIVERY   the real relay wrapper, the next tool call after that turn-end: one model-visible message carrying the
               LOOP-STALL text and the CTX line, then silence (verification outcome 1). Consecutive notices differ, because
               the harness de-duplicates identical hook context (guard-1680).
  * REACHABLE  the relay is a PostToolUse child for the tools an agent calls, read from the real registry: a carrier that is
               not registered is a notice nobody receives.

Runs under the environment the harness gives a hook (no MIND_* variables, guard-1742); STORAGE_BACKEND=local (guard-955).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REAL_ROOT = SCRIPTS.parent.parent
for _p in (str(TESTS), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import loop_stall_notice as lsn  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_stop_hook_gate_integration import (  # noqa: E402
    AGENT, RUNNER_SID, _agent_dir, _blocked, _build_runner_root, _live_job, _run_hook_as_runner)
from test_stop_hook_in_flight_integration import _hook_log  # noqa: E402

SID = "sid-aaaa-1111-2222"
VERDICT = {"verdict": "pause", "streak": 4, "stalled_seconds": 2400.0, "pause_threshold": 4, "stop_threshold": 10,
           "budget_zone": "normal", "rc": 1}
CTX = "CTX: raw 25% | of-autocompact 52% | zone normal | to-compact 230,000 tokens | env 600000/80 | updated 2026-11-03T01:10:45"
# What context-budget-banner.sh reads; its output for this file is CTX above.
BUDGET = {"used_pct": 25.0, "pct_to_autocompact": 52.0, "zone": "normal", "headroom_tokens": 230000,
          "updated_at": "2026-11-03T01:10:45",
          "env_seen": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "600000", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80"}}
NOTICE = lsn.NOTICE_FILENAME


# =============================================================================================================================
# MODULE
# =============================================================================================================================

def _write(d, *, now=None, sid=SID, verdict=VERDICT, ctx=CTX):
    return lsn.write(d, sid, verdict, ctx, now=now)


def test_render_names_the_turn_end_the_threshold_the_frozen_time_and_the_sensor_line():
    text = lsn.render(VERDICT, CTX)
    assert "LOOP-STALL PAUSE (turn-end #4 of 10)" in text
    assert "frozen 2400s over 4 turn-ends" in text
    assert "This fence writes stop-requested at turn-end #10" in text
    assert "A sleep is not progress" in text
    # the fence's own statement of what the verdict does and does not establish, with the recorded zone
    assert "cause NOT established -- context budget zone: normal" in text
    assert text.endswith("\n" + CTX), "the measured sensor line must close the message"


def test_render_does_not_repeat_the_block_paths_advice_to_an_agent_that_is_already_asleep():
    text = lsn.render(VERDICT, CTX)
    assert "pause instead of re-entering" not in text
    assert "Skill('aspirations') args='loop'" in text


def test_render_differs_at_every_turn_end_so_the_harness_cannot_de_duplicate_it():
    # guard-1680: identical hook context is de-duplicated per session
    a = lsn.render({**VERDICT, "streak": 4}, CTX)
    b = lsn.render({**VERDICT, "streak": 5}, CTX)
    assert a != b


@pytest.mark.parametrize("ctx", ["", "   ", None])
def test_render_without_a_sensor_line_ends_at_the_text(ctx):
    text = lsn.render(VERDICT, ctx)
    assert "\n" not in text and text.endswith("by you.")


def test_render_never_raises_on_a_verdict_with_missing_fields():
    assert "LOOP-STALL PAUSE" in lsn.render({}, "")


def test_a_written_notice_is_delivered_once_to_its_session(tmp_path):
    path = _write(tmp_path)
    assert path == tmp_path / NOTICE
    msg = lsn.take(tmp_path, SID)
    assert msg is not None and "LOOP-STALL PAUSE (turn-end #4 of 10)" in msg and CTX in msg
    assert not path.exists()
    assert lsn.take(tmp_path, SID) is None, "a notice is delivered once"


def test_the_record_carries_its_schema_owner_and_birth(tmp_path):
    t = time.time()
    _write(tmp_path, now=t)
    rec = json.loads((tmp_path / NOTICE).read_text(encoding="utf-8"))
    assert rec["schema"] == lsn.SCHEMA == 1
    assert rec["sid"] == SID and rec["streak"] == 4 and rec["stop_threshold"] == 10
    assert rec["written_at"] == pytest.approx(t)
    assert rec["message"] == lsn.render(VERDICT, CTX)


def test_a_write_leaves_no_temporary_file_behind(tmp_path):
    _write(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [NOTICE]


def test_a_second_write_replaces_the_first(tmp_path):
    _write(tmp_path)
    _write(tmp_path, verdict={**VERDICT, "streak": 5})
    assert "turn-end #5 of 10" in lsn.take(tmp_path, SID)


def test_another_session_neither_receives_nor_consumes_the_notice(tmp_path):
    _write(tmp_path)
    assert lsn.take(tmp_path, "someone-else") is None
    assert (tmp_path / NOTICE).exists(), "an observer's tool call must not eat the loop's notice"
    assert lsn.take(tmp_path, SID) is not None, "the owner still receives it"


@pytest.mark.parametrize("sid", ["", None])
def test_a_caller_with_no_session_id_receives_nothing_and_consumes_nothing(tmp_path, sid):
    _write(tmp_path)
    assert lsn.take(tmp_path, sid) is None
    assert (tmp_path / NOTICE).exists()


def test_an_old_notice_is_dropped_not_delivered(tmp_path):
    _write(tmp_path, now=time.time() - lsn.MAX_AGE_S - 5)
    assert lsn.take(tmp_path, SID) is None
    assert not (tmp_path / NOTICE).exists(), "nothing else consumes it: the fast path would see it forever"


def test_a_notice_just_inside_the_age_limit_is_delivered(tmp_path):
    # the boundary control for the test above: the limit, not the clock, is what drops the old one
    _write(tmp_path, now=time.time() - lsn.MAX_AGE_S + 60)
    assert lsn.take(tmp_path, SID) is not None


def test_a_notice_the_diary_has_outlived_is_dropped(tmp_path):
    # the diary advancing is the event that resets the fence's own streak: the stall the notice describes has ended
    t = time.time()
    _write(tmp_path, now=t - 100)
    diary = tmp_path / lsn.DIARY_FILENAME
    diary.write_text("{}\n", encoding="utf-8")
    os.utime(diary, (t - 50, t - 50))
    assert lsn.take(tmp_path, SID) is None
    assert not (tmp_path / NOTICE).exists()


def test_a_diary_older_than_the_notice_does_not_obsolete_it(tmp_path):
    t = time.time()
    _write(tmp_path, now=t - 100)
    diary = tmp_path / lsn.DIARY_FILENAME
    diary.write_text("{}\n", encoding="utf-8")
    os.utime(diary, (t - 3000, t - 3000))
    assert lsn.take(tmp_path, SID) is not None


def test_an_obsolete_notice_is_dropped_even_for_a_caller_that_does_not_own_it(tmp_path):
    t = time.time()
    _write(tmp_path, now=t - 100)
    diary = tmp_path / lsn.DIARY_FILENAME
    diary.write_text("{}\n", encoding="utf-8")
    os.utime(diary, (t - 50, t - 50))
    assert lsn.take(tmp_path, "someone-else") is None
    assert not (tmp_path / NOTICE).exists()


@pytest.mark.parametrize("body", ["{not json", "[]", json.dumps({"sid": SID, "written_at": time.time()}),
                                  json.dumps({"sid": SID, "message": "m"}), ""])
def test_an_unreadable_notice_is_dropped(tmp_path, body):
    (tmp_path / NOTICE).write_text(body, encoding="utf-8")
    assert lsn.take(tmp_path, SID) is None
    assert not (tmp_path / NOTICE).exists()


def test_taking_from_a_directory_with_no_notice_is_none(tmp_path):
    assert lsn.take(tmp_path, SID) is None


def test_a_notice_that_cannot_be_claimed_is_not_delivered(tmp_path, monkeypatch):
    _write(tmp_path)

    def refuse(*_a, **_k):
        raise PermissionError("no")

    monkeypatch.setattr(lsn.os, "replace", refuse)
    assert lsn.take(tmp_path, SID) is None
    assert (tmp_path / NOTICE).exists(), "delivery without a claim could deliver twice"


def test_two_tool_calls_racing_for_one_notice_deliver_it_exactly_once(tmp_path):
    _write(tmp_path)
    n = 8
    barrier = threading.Barrier(n)
    got = []

    def go():
        barrier.wait()
        got.append(lsn.take(tmp_path, SID))

    threads = [threading.Thread(target=go) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(got) == n
    assert sum(m is not None for m in got) == 1, got


def test_clear_removes_the_notice_and_is_idempotent(tmp_path):
    _write(tmp_path)
    lsn.clear(tmp_path)
    assert not (tmp_path / NOTICE).exists()
    lsn.clear(tmp_path)


def _cli(*args, stdin="", env=None):
    return subprocess.run([sys.executable, str(SCRIPTS / "loop_stall_notice.py"), *args], input=stdin, capture_output=True,
                          text=True, env={**os.environ, **(env or {})}, timeout=60)


def test_cli_write_takes_the_verdict_from_stdin_and_the_sensor_line_from_the_environment(tmp_path):
    p = _cli("write", "--session-dir", str(tmp_path), "--sid", SID, stdin=json.dumps(VERDICT), env={"LOOP_STALL_CTX_LINE": CTX})
    assert p.returncode == 0 and p.stdout.strip() == str(tmp_path / NOTICE)
    assert CTX in lsn.take(tmp_path, SID)


def test_cli_write_fails_open_with_a_stderr_line_on_bad_input(tmp_path):
    p = _cli("write", "--session-dir", str(tmp_path), "--sid", SID, stdin="not json")
    assert p.returncode == 1 and "[loop_stall_notice]" in p.stderr
    assert not (tmp_path / NOTICE).exists()


def test_cli_write_into_a_missing_directory_is_rc_1(tmp_path):
    p = _cli("write", "--session-dir", str(tmp_path / "nowhere"), "--sid", SID, stdin=json.dumps(VERDICT))
    assert p.returncode == 1 and "[loop_stall_notice]" in p.stderr


# =============================================================================================================================
# Roots seeded to the pause rung, shared by WRAPPER / HOOK / DELIVERY
# =============================================================================================================================

def _seeded_root(tmp_path, *, prior=3, verb="ALLOW", job=True, ctx=True, state="RUNNING"):
    """A runner root whose stop-hook log already holds `prior` turn-ends for RUNNER_SID, the oldest 45 minutes ago.

    With no diary the fence anchors on the first logged turn-end, so the run's own turn-end makes streak prior+1 and the
    frozen time ~45 min: prior=3 lands on the pause rung (4 turn-ends, >= 900 s), prior=1 is below it (hold).
    """
    world = tmp_path / "world"
    world.mkdir()
    meta = tmp_path / "meta_gate"
    meta.mkdir()
    root = _build_runner_root(tmp_path, world, meta, state)
    sess = _agent_dir(root) / "session"
    if job:
        (sess / "background-jobs.yaml").write_text(yaml.safe_dump({"jobs": [_live_job(RUNNER_SID)]}), encoding="utf-8")
    if ctx:
        (sess / "context-budget.json").write_text(json.dumps(BUDGET), encoding="utf-8")
    now = datetime.now()
    gate = " gate=background-jobs" if verb == "ALLOW" else ""
    (root / "core" / "logs" / "stop-hook.log").write_text("".join(
        "%s %s%s sid=%s agent=%s runner_token=x\n" % (
            (now - timedelta(minutes=45 - 5 * i)).strftime("%Y-%m-%dT%H:%M:%S"), verb, gate, RUNNER_SID, AGENT)
        for i in range(prior)), encoding="utf-8")
    return root


def _notice_path(root):
    return _agent_dir(root) / "session" / NOTICE


def _hook_env_clean():
    env = os.environ.copy()
    env.pop("MIND_SID", None)
    env.pop("MIND_AGENT", None)
    env["STORAGE_BACKEND"] = "local"
    return env


# =============================================================================================================================
# WRAPPER
# =============================================================================================================================

def _run_fence(root, *, allow_mode):
    env = _hook_env_clean()
    env.pop("FENCE_ALLOW_PATH", None)
    env.pop("FENCE_ROLE", None)
    env.update({"MIND_AGENT": AGENT, "HOOK_SID": RUNNER_SID, "HOOK_LOG": str(root / "core" / "logs" / "stop-hook.log")})
    if allow_mode:
        env["FENCE_ALLOW_PATH"] = "1"
    return subprocess.run([BASH, str(root / "core" / "scripts" / "loop-exhaustion-fence.sh")], capture_output=True, text=True,
                          env=env, timeout=120)


def test_wrapper_allow_mode_at_the_pause_rung_leaves_the_notice_and_keeps_its_own_output(tmp_path):
    root = _seeded_root(tmp_path, prior=4)
    p = _run_fence(root, allow_mode=True)
    assert p.returncode == 1 and p.stdout.startswith("LOOP-STALL PAUSE: turn-end #4 for this session"), p
    rec = json.loads(_notice_path(root).read_text(encoding="utf-8"))
    assert rec["sid"] == RUNNER_SID and rec["streak"] == 4
    assert "LOOP-STALL PAUSE (turn-end #4 of 10)" in rec["message"]
    assert CTX in rec["message"], "the CURRENT sensor line must travel with the notice"
    assert "context budget zone: normal" in rec["message"]


def test_wrapper_block_mode_at_the_pause_rung_is_unchanged_and_writes_no_notice(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    allow_root = _seeded_root(tmp_path / "a", prior=4)
    block_root = _seeded_root(tmp_path / "b", prior=4)
    in_allow = _run_fence(allow_root, allow_mode=True)
    in_block = _run_fence(block_root, allow_mode=False)
    assert not _notice_path(block_root).exists()
    assert _notice_path(allow_root).exists(), "control: the same seed in ALLOW mode does leave one"
    # the text embeds the seconds the diary has been frozen, read from the wall clock at each run: two runs a second
    # apart differ there and nowhere else
    elapsed = lambda s: re.sub(r"frozen \d+s", "frozen Ns", s)  # noqa: E731
    assert (in_block.returncode, elapsed(in_block.stdout)) == (in_allow.returncode, elapsed(in_allow.stdout)), (
        "the two modes must differ in the notice file and nothing else")
    assert "frozen Ns" in elapsed(in_allow.stdout), "control: the normalised field is really there"


@pytest.mark.parametrize("allow_mode", [True, False])
def test_wrapper_below_the_pause_rung_is_silent_and_touches_no_notice(tmp_path, allow_mode):
    """A hold writes nothing and deletes nothing, in either mode. A notice that outlived its stall is the relay's to
    judge (`take` drops it once the diary has advanced), so the hot ALLOW path does no file work when it holds."""
    root = _seeded_root(tmp_path, prior=1)
    lsn.write(_agent_dir(root) / "session", RUNNER_SID, VERDICT, CTX)
    before = _notice_path(root).read_bytes()
    p = _run_fence(root, allow_mode=allow_mode)
    assert p.returncode == 0 and p.stdout == ""
    assert _notice_path(root).read_bytes() == before


def test_wrapper_allow_mode_survives_a_notice_that_cannot_be_written(tmp_path):
    root = _seeded_root(tmp_path, prior=4)
    (root / "core" / "scripts" / "loop_stall_notice.py").unlink()
    p = _run_fence(root, allow_mode=True)
    assert p.returncode == 1 and p.stdout.startswith("LOOP-STALL PAUSE: turn-end #4"), "the verdict must not depend on the notice"
    assert "WARN: pause decided" in p.stderr and "notice was not written" in p.stderr
    assert not _notice_path(root).exists()


# =============================================================================================================================
# HOOK: the real stop hook, Gate 2.6
# =============================================================================================================================

def test_gate_2_6_leaves_the_notice_at_the_pause_rung_and_changes_no_decision(tmp_path):
    (tmp_path / "fired").mkdir()
    (tmp_path / "held").mkdir()
    fired_root = _seeded_root(tmp_path / "fired", prior=3)
    held_root = _seeded_root(tmp_path / "held", prior=1)
    fired = _run_hook_as_runner(fired_root)
    held = _run_hook_as_runner(held_root)

    for proc, root in ((fired, fired_root), (held, held_root)):
        assert proc.returncode == 0, proc.stderr[-1500:]
        assert "gate=background-jobs" in _hook_log(root).splitlines()[-1], _hook_log(root)
        assert not _blocked(proc)
    # outcome 2: the decision is a function of the jobs, never of the fence
    assert (fired.returncode, fired.stdout) == (held.returncode, held.stdout) == (0, "")
    # ...and the one thing that does differ is the notice
    rec = json.loads(_notice_path(fired_root).read_text(encoding="utf-8"))
    assert rec["sid"] == RUNNER_SID and "turn-end #4 of 10" in rec["message"] and CTX in rec["message"]
    assert not _notice_path(held_root).exists()


def test_gate_2_6_stderr_reaches_the_hook_log_so_a_failed_notice_is_visible(tmp_path):
    root = _seeded_root(tmp_path, prior=3)
    (root / "core" / "scripts" / "loop_stall_notice.py").unlink()
    proc = _run_hook_as_runner(root)
    log = _hook_log(root)
    assert proc.returncode == 0 and proc.stdout == "" and not _blocked(proc), "a failed notice must not change the decision"
    assert "WARN: pause decided" in log and "notice was not written" in log, log


def test_the_block_path_still_blocks_with_the_pause_text_and_writes_no_notice(tmp_path):
    root = _seeded_root(tmp_path, prior=3, verb="BLOCK", job=False)
    proc = _run_hook_as_runner(root)
    assert proc.returncode == 0 and _blocked(proc), proc.stdout[-800:]
    assert "LOOP-STALL PAUSE" in json.loads(proc.stdout)["reason"], "the BLOCK-path call is unchanged"
    assert not _notice_path(root).exists()


# =============================================================================================================================
# DELIVERY: the next tool call after the turn-end
# =============================================================================================================================

def _run_relay(root, sid=RUNNER_SID, tool="Bash"):
    return subprocess.run([BASH, str(root / "core" / "scripts" / "stop-signal-relay.sh")],
                          input=json.dumps({"session_id": sid, "tool_name": tool}), capture_output=True, text=True,
                          env=_hook_env_clean(), timeout=60)


def _context_of(proc):
    out = json.loads(proc.stdout)
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    return out["hookSpecificOutput"]["additionalContext"]


def test_the_next_tool_call_after_the_turn_end_shows_the_model_the_notice_and_the_ctx_line_once(tmp_path):
    """Verification outcome 1, end to end: real stop hook, real relay wrapper, no stubs."""
    root = _seeded_root(tmp_path, prior=3)
    turn_end = _run_hook_as_runner(root)
    assert turn_end.returncode == 0 and turn_end.stdout == "", "the turn-end itself is still silent: the hook did not change"

    first = _run_relay(root)
    assert first.returncode == 0 and first.stderr == ""
    ctx = _context_of(first)
    assert "LOOP-STALL PAUSE (turn-end #4 of 10)" in ctx
    assert CTX in ctx, "the measured sensor line must reach the model beside the notice"
    assert not _notice_path(root).exists()

    again = _run_relay(root)
    assert again.returncode == 0 and again.stdout == "", "delivered once"


def test_consecutive_notices_differ_so_none_is_swallowed_as_a_repeat(tmp_path):
    root = _seeded_root(tmp_path, prior=3)
    _run_hook_as_runner(root)
    first = _context_of(_run_relay(root))
    _run_hook_as_runner(root)
    second = _context_of(_run_relay(root))
    assert "turn-end #4 of 10" in first and "turn-end #5 of 10" in second
    assert first != second


def test_a_stop_request_outranks_the_notice(tmp_path):
    root = _seeded_root(tmp_path, prior=3)
    _run_hook_as_runner(root)
    (_agent_dir(root) / "session" / "stop-requested").write_text("", encoding="utf-8")  # a tmp root, never the live agent
    ctx = _context_of(_run_relay(root))
    assert "STOP REQUESTED AND STILL UNCONSUMED" in ctx and "LOOP-STALL" not in ctx
    assert _notice_path(root).exists(), "the notice is not consumed by a call that delivered the stop instead"


def test_a_session_that_does_not_own_the_notice_receives_nothing_and_leaves_it(tmp_path):
    root = _seeded_root(tmp_path, prior=3)
    _run_hook_as_runner(root)
    observer = "observer-sid-5555-6666"
    bdir = _agent_dir(root) / "sessions" / observer
    bdir.mkdir(parents=True)
    (bdir / "binding.yaml").write_text(f"agent: {AGENT}\nmode: assistant\n", encoding="utf-8")
    seen = _run_relay(root, sid=observer)
    assert seen.returncode == 0 and seen.stdout == ""
    assert _notice_path(root).exists()
    assert "LOOP-STALL PAUSE" in _context_of(_run_relay(root))


def test_a_notice_whose_stall_has_ended_is_dropped_not_delivered(tmp_path):
    """The agent advanced the loop between the turn-end and the tool call: the diary moved, so the stall the notice
    describes is over. Nothing deleted the file at the hold; the relay's own obsolescence check does."""
    root = _seeded_root(tmp_path, prior=3)
    _run_hook_as_runner(root)
    assert _notice_path(root).exists()
    diary = _agent_dir(root) / "session" / lsn.DIARY_FILENAME
    diary.write_text("{}\n", encoding="utf-8")
    later = time.time() + 5  # explicit: a coarse file clock can stamp a just-written file earlier than time.time()
    os.utime(diary, (later, later))
    p = _run_relay(root)
    assert p.returncode == 0 and p.stdout == ""
    assert not _notice_path(root).exists()


def test_an_idle_agent_gets_no_notice_and_the_file_is_cleared(tmp_path):
    root = _seeded_root(tmp_path, prior=3)
    _run_hook_as_runner(root)
    (_agent_dir(root) / "session" / "agent-state").write_text("IDLE", encoding="utf-8")
    p = _run_relay(root)
    assert p.returncode == 0 and p.stdout == ""
    assert not _notice_path(root).exists(), "nothing else would ever consume it, and the fast path would see it forever"


def test_a_stopping_loop_gets_no_notice(tmp_path):
    root = _seeded_root(tmp_path, prior=3)
    _run_hook_as_runner(root)
    (_agent_dir(root) / "session" / "stop-loop").write_text("", encoding="utf-8")
    p = _run_relay(root)
    assert p.returncode == 0 and p.stdout == ""


# =============================================================================================================================
# REACHABLE
# =============================================================================================================================

@pytest.mark.parametrize("tool", ["Bash", "Read", "Edit", "Write", "Skill", "ScheduleWakeup", "Agent"])
def test_the_relay_is_a_post_tool_child_for(tool):
    """From the REAL registry. A notice only reaches the model at a tool call the relay is registered for."""
    p = subprocess.run([sys.executable, str(SCRIPTS / "hook_dispatch.py"), "explain", "post", tool], capture_output=True,
                       text=True, cwd=str(REAL_ROOT), timeout=60)
    assert p.returncode == 0, p.stderr[-800:]
    children = json.loads(p.stdout)["children"]
    assert sum("stop-signal-relay.sh" in c["command"] for c in children) == 1, children


def test_the_notice_is_a_registered_session_file_that_a_crash_recovery_clears():
    manifest = yaml.safe_load((REAL_ROOT / "core" / "config" / "session-manifest.yaml").read_text(encoding="utf-8"))
    entries = [e for e in manifest["files"] if e["file"] == NOTICE]
    assert len(entries) == 1, entries
    e = entries[0]
    assert e["recovery_action"] == "clear", "a notice surviving a crash describes a stall that has ended"
    assert e["sync_tier"] == "machine_local", "the turn-ends it counts are this machine's session's"
