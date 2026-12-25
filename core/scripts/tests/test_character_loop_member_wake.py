"""Member-line wake (): a member's line waiting in the workspace say
inbox ends a wait at once, instead of the wait running out its full duration
and delivering the line late.

The delivery surface (measured 2026-12-18, D8' replay g-391-127): a member's
line is written to the harness's single-slot say inbox (<workspace>/.say);
the harness consumes it only at an iteration boundary, and a boundary never
fires inside one foreground Bash call — so the character loop's MAX_WAIT_S=500
wait swallowed the line for 540.7 s and 277.8 s on the two member lines of
that run. The fix is receiver-side: interruptible-sleep.sh polls the inbox
each second (blocker class) and exits 2, which the loop already reads as
"something was delivered: answer it".

These cases run the REAL sleep script (the same shape as
test_interruptible_sleep_signal_class.sh) against an isolated agent dir and
the MIND_SAY_FILE test seam. The first case is the regression the goal
names: on the pre-fix script the inbox is never polled, the sleep runs its
full duration and returns 0 — the assertion on rc=2 fails.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))  # _bash_helpers lives beside the tests
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

INT_SLEEP = str(SCRIPT_DIR.parent / "interruptible-sleep.sh")


def _run_sleep(tmp_path: Path, agent_name: str, seconds: int,
               say: Path | None, env_extra: dict | None = None) -> tuple[int, float]:
    """Run interruptible-sleep.sh in an isolated agent dir; return (rc, elapsed).

    MIND_AGENT_DIR is the script's test seam for the agent dir (the same
    pattern as test_interruptible_sleep_signal_class.sh); MIND_SAY_FILE is
    this fix's seam for the inbox location (PROJECT_ROOT resolves from the
    script's own location, so a test cannot point it at a tmp root otherwise).
    """
    agent_dir = tmp_path / "agents" / agent_name
    (agent_dir / "session").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "MIND_AGENT": agent_name,
        "MIND_AGENT_DIR": str(agent_dir),
        "WAKE_DEBOUNCE_SECONDS": "0",
        "WAKE_BLOCKER_ONLY": "1",
        "MIND_SKIP_PY_SHIM": "1",
        "MIND_SKIP_PLATFORM_MEMO": "1",
    })
    if say is not None:
        env["MIND_SAY_FILE"] = str(say)
    env.update(env_extra or {})
    started = time.monotonic()
    proc = subprocess.run([BASH, INT_SLEEP, str(seconds)], env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=seconds + 30)
    return proc.returncode, time.monotonic() - started


def test_a_pending_member_line_ends_the_wait_at_once(tmp_path):
    """The regression: a fresh .say breaks the sleep with rc=2 well before its
    duration. Pre-fix the inbox is never polled: the sleep runs the full 5 s
    and returns 0, so this fails on the old wait code."""
    say = tmp_path / ".say"
    say.write_text("Read me today's note, please.\n", encoding="utf-8")
    # Stamp the mtime in the future so it reads as a mid-sleep arrival even
    # across a second boundary (the same +30 s stamp the signal-class suite
    # uses; cases exit at i=0/1, so the far stamp adds no runtime).
    future = int(time.time()) + 30
    os.utime(say, (future, future))
    rc, elapsed = _run_sleep(tmp_path, "_g391312-wake", 5, say)
    assert rc == 2, f"a pending member line must exit 2 (wake); got rc={rc}"
    assert elapsed < 4, f"the wait must end at once, not run its 5 s; took {elapsed:.1f}s"
    # NOT consumed: the harness owns exactly-once delivery of the inbox, and
    # a delete here would lose the member's line.
    assert say.exists(), "the sleep script consumed the .say; only the harness may"


def test_a_preexisting_member_line_wakes_immediately(tmp_path):
    """: a .say that predates the call's start is UNDELIVERED (the
    vessel CLI deletes .say on delivery, so a surviving file means the line is
    still pending). The sleep must wake on it immediately, regardless of mtime.
    Pre-fix the stale guard (mtime >= STALE_BEFORE) skipped it and the sleep
    ran its full duration — this test fails on those bytes."""
    say = tmp_path / ".say"
    say.write_text("a held line from the vessel\n", encoding="utf-8")
    past = int(time.time()) - 120
    os.utime(say, (past, past))
    rc, elapsed = _run_sleep(tmp_path, "_g391325-held", 5, say)
    assert rc == 2, f"a preexisting (held) .say must wake; got rc={rc}"
    assert elapsed < 4, f"the held case must wake at once; took {elapsed:.1f}s"
    assert say.exists(), "the sleep script must not consume the .say"


def test_no_member_line_completes_the_wait(tmp_path):
    """The ordinary case is unchanged: no inbox, the sleep runs out and
    returns 0."""
    rc, elapsed = _run_sleep(tmp_path, "_g391312-quiet", 2, None)
    assert rc == 0, f"an empty inbox must complete the wait; got rc={rc}"
    assert elapsed >= 1.5, f"the quiet case must run its duration; took {elapsed:.1f}s"


def test_a_member_line_ends_the_idle_wait_the_one_loop_gives(tmp_path):
    """: the one loop's idle wait runs this script under QUIESCENCE_SLEEP=1 (_sleep_directive.py), and it ends on a
    member's line as the small loop's wait does: rc=2, at once, the inbox left for the harness. A Mind with a body waits with
    body-manners.sh rest instead (test_body_manners.py: test_a_members_line_ends_the_rest_and_is_left_for_the_harness)."""
    say = tmp_path / ".say"
    say.write_text("Read me today's note, please.\n", encoding="utf-8")
    future = int(time.time()) + 30
    os.utime(say, (future, future))
    rc, elapsed = _run_sleep(tmp_path, "_g391336-idle", 5, say, env_extra={"QUIESCENCE_SLEEP": "1"})
    assert rc == 2, f"a pending member line must end an idle wait with exit 2; got rc={rc}"
    assert elapsed < 4, f"the idle wait must end at once, not run its 5 s; took {elapsed:.1f}s"
    assert say.exists(), "the sleep script consumed the .say; only the harness may"


# --- : an urgent event that the harness has queued and not handed over yet ---------------------------------


@pytest.fixture()
def looks(tmp_path):
    """(rc, what it printed) of a wait whose one-second steps take no time: `sleep` is a stand-in that prints `slept N` and runs the
    N-th of `after`, shell code with $QUEUE and $SIGNAL in it, so an event lands exactly between two looks. The script runs in a
    tree of its own, because it looks for the queue in the project root that _paths.sh names."""
    scripts, session = tmp_path / "core" / "scripts", tmp_path / "agents" / "rowan" / "session"
    for folder in (scripts, session):
        folder.mkdir(parents=True)
    shutil.copy(INT_SLEEP, scripts / "interruptible-sleep.sh")
    (scripts / "_paths.sh").write_text(f'AGENT_DIR="{session.parent.as_posix()}"\nPROJECT_ROOT="{tmp_path.as_posix()}"\n',
                                       encoding="utf-8", newline="\n")
    env = dict(os.environ, WAKE_DEBOUNCE_SECONDS="0", WAKE_BLOCKER_ONLY="1", BASH_ENV=(tmp_path / "steps.sh").as_posix(),
               QUEUE=(tmp_path / ".observation-urgent").as_posix(), SIGNAL=(session / "perception-received").as_posix())
    env.pop("MIND_SAY_FILE", None)

    def run(seconds, *after):
        steps = "\n".join(f"{n}) {code} ;;" for n, code in enumerate(after, 1) if code)
        (tmp_path / "steps.sh").write_text(
            f'N=0\nsleep() {{\nN=$((N + 1)); echo "slept $N"\ncase $N in\n{steps}\n*) : ;;\nesac\n}}\n', encoding="utf-8", newline="\n")
        done = subprocess.run([BASH, (scripts / "interruptible-sleep.sh").as_posix(), str(seconds)], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=60)
        return done.returncode, done.stdout
    return run


def _slept(steps, *woken):
    return "".join(f"slept {n}\n" for n in range(1, steps + 1)) + "".join(f"WAKE_SOURCE {name}\n" for name in woken)


def _event(tmp_path, seconds_ago):
    """An urgent event as the vessel leaves it: the queue in the workspace root, and the signal that its hook raises."""
    queue, signal = tmp_path / ".observation-urgent", tmp_path / "agents" / "rowan" / "session" / "perception-received"
    for path in (queue, signal):
        path.write_text('{"envelopeVersion": 1, "kind": "urgent"}', encoding="utf-8")
        os.utime(path, (time.time() - seconds_ago,) * 2)
    return queue, signal


def test_an_event_that_came_while_the_model_wrote_ends_the_wait_at_the_second_look(looks, tmp_path):
    queue, signal = _event(tmp_path, 40)
    assert looks(9) == (2, _slept(1, "observation-urgent"))
    assert queue.exists() and not signal.exists()  # the harness hands the event over and deletes the queue, never this script


def test_an_event_during_the_wait_ends_it_by_its_signal_and_leaves_none_behind(looks, tmp_path):
    """The hook raises the signal a moment after the event is queued. A wait that ended on the queue in between left the signal to
    end the one loop's next rest, which counts a wake from 30 s before it, with nothing new."""
    assert looks(9, "", 'touch "$QUEUE"', 'touch "$SIGNAL"') == (2, _slept(3, "perception-received"))
    assert not (tmp_path / "agents" / "rowan" / "session" / "perception-received").exists()


def test_a_queue_that_was_handed_over_between_two_looks_is_not_seen_twice(looks):
    """A sleep in the background runs on while the harness hands an event over, and the next event gets a second look of its own."""
    assert looks(9, 'touch "$QUEUE"', 'rm "$QUEUE"', 'touch "$QUEUE"', 'touch "$SIGNAL"') == (2, _slept(4, "perception-received"))


def test_a_queue_that_nobody_can_read_ends_no_wait(looks, tmp_path):
    """The harness deletes a queue it can't parse, but one it can't read stays, and would end every wait the moment it began."""
    queue, _ = _event(tmp_path, 40)
    queue.chmod(0)
    if os.access(queue, os.R_OK):
        pytest.skip("this user can read every file")
    assert looks(9) == (0, _slept(9))
