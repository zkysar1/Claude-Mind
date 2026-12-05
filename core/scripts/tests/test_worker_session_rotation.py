"""Worker session rotation at the unit boundary ( lever 5).

WHAT THIS PINS
--------------
Rule reading that brings no new text grows with a worker session's compactions (2.2% of
model calls before the first, 15.3% after two, measured 11-19/20 on the zc Bodies), and a
restart ends it where a note and a plain-words rail did not. So:

(1) `session_compactions` counts the harness transcript's compact_boundary rows, and only
    those; no transcript is None, never 0.
(2) `rotation_decision` rotates only a session on trial (rotate-trial in its dir) that holds
    no goal, has no operator stop, no failed or running rotation, and has compacted
    ROTATE_AFTER_COMPACTIONS times or more.
(3) `select-walk` at that boundary arms the rotation (the genuine-close sentinel, the armed
    marker, the helper) and prints no row, only the ROTATE line; without the trial file it
    walks as before. claim-top passes the ROTATE line on. A walk whose held-progress check
    handed a goal back does not rotate (that hand-back asks for one line of findings first);
    one that handed back only a goal reserved for the reducer still does.
(4) worker-rotate.sh, against a fake harness: closes the old session if no stop hook did,
    says /clear, carries the trial file into the new session and says the join note; calls
    itself off (sentinel and marker removed, rotate-failed written) when the turn never
    ends; never says over a pending say; does nothing when the session changed or was stopped.
(5) worker-rotate.sh takes an IDLE-STALE Body as idle (2026-12-01): a status reading working
    with no call, no tool and 0 model calls and tools this turn, whose own .busy marker is over
    WORKER_ROTATE_STALE s old, is a turn cancelled before its first step with the REPL back at
    its prompt. On 11-30 the helper read that as a turn that never ends, called itself off, and
    two Bodies sat idle with no wake for 11 h and 8 h. Anything less than all of it is
    still a running turn, and the call-off waits long enough for the gate to see the marker go
    stale.
(6) worker-rotate.sh says /clear again each time the Body is back at an idle prompt on its
    closed old session (2026-12-04): a /clear said 5 s after one Body's close started no
    session, the Body stayed busy on the closed session past the end of the helper's wait, so
    its one re-say never went out, and the closed Body sat idle with no wake until a fleet
    check restarted it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import worker_execute as we  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  guard-580: never a bare "bash" argv

OLD = "0ld5e55-aaaa-bbbb-cccc-000000000001"
NEW = "9e95e55-aaaa-bbbb-cccc-000000000002"
AGENT = "testagent"


def _transcript(tdir: Path, sid: str, compactions: int) -> None:
    rows = [{"type": "user", "message": "please compact the notes"},  # not a boundary
            "not json at all \"compact"]
    rows += [{"type": "system", "subtype": "compact_boundary"} for _ in range(compactions)]
    tdir.mkdir(parents=True, exist_ok=True)
    with open(tdir / f"{sid}.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")


def _session(tmp_path: Path, trial=True) -> Path:
    d = tmp_path / "agents" / AGENT / "sessions" / OLD
    d.mkdir(parents=True)
    if trial:
        (d / we.ROTATE_TRIAL_FILENAME).write_text("", encoding="utf-8")
    return d


# -- (1) counting ----------------------------------------------------------------

def test_compactions_count_only_boundary_rows(tmp_path):
    _transcript(tmp_path / "t", OLD, 2)
    assert we.session_compactions(OLD, tmp_path / "t") == 2


def test_no_transcript_is_none_not_zero(tmp_path):
    (tmp_path / "t").mkdir()
    assert we.session_compactions(OLD, tmp_path / "t") is None


# -- (2) the decision --------------------------------------------------------------

def test_decision_rotates_a_trial_session_with_enough_compactions(tmp_path):
    d = _session(tmp_path)
    _transcript(tmp_path / "t", OLD, we.ROTATE_AFTER_COMPACTIONS)
    assert we.rotation_decision(d, OLD, [], tmp_path / "t") == ("rotate", we.ROTATE_AFTER_COMPACTIONS)


@pytest.mark.parametrize("case,expect", [
    ("no-trial", "off"), ("held", "held"), ("store-silent", "held"), ("stop", "stopped"),
    ("failed", "failed"), ("armed", "armed"), ("no-transcript", "unreadable"), ("one", "below"),
])
def test_decision_refuses_every_other_case(tmp_path, case, expect):
    d = _session(tmp_path, trial=case != "no-trial")
    if case != "no-transcript":
        _transcript(tmp_path / "t", OLD, 1 if case == "one" else 5)
    else:
        (tmp_path / "t").mkdir()
    held = {"held": [{"goal_id": "g-1"}], "store-silent": None}.get(case, [])
    marker = {"stop": "stop-requested", "failed": we.ROTATE_FAILED_FILENAME,
              "armed": we.ROTATE_ARMED_FILENAME}.get(case)
    if marker:
        (d / marker).write_text("", encoding="utf-8")
    assert we.rotation_decision(d, OLD, held, tmp_path / "t")[0] == expect


# -- (3) select-walk and claim-top ---------------------------------------------------

@pytest.fixture
def walk_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_SID", OLD)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    monkeypatch.setattr(we, "held_claims", lambda sid: [])
    monkeypatch.setattr(we, "agent_session_dir", lambda a, s: tmp_path / "agents" / a / "sessions" / s)
    monkeypatch.setattr(we, "HARNESS_TRANSCRIPTS_DIR", tmp_path / "t")

    def _no_walk():
        raise RuntimeError("walk reached")
    monkeypatch.setattr(we, "_ranked_rows", _no_walk)
    armed = []

    def _arm(agent, sid, d, n, helper=None):
        armed.append((agent, sid, Path(d), n))
        return True
    monkeypatch.setattr(we, "arm_rotation", _arm)
    return armed


def test_select_walk_arms_a_due_rotation_and_shows_no_row(tmp_path, walk_env, capsys):
    _session(tmp_path)
    _transcript(tmp_path / "t", OLD, 3)
    assert we._main(["select-walk", "--top", "10"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == []
    assert we.ROTATE_MARK in err and "end this turn now" in err and "guard-3479" in err
    assert walk_env == [(AGENT, OLD, tmp_path / "agents" / AGENT / "sessions" / OLD, 3)]


def test_select_walk_without_the_trial_file_walks_as_before(tmp_path, walk_env, capsys):
    _session(tmp_path, trial=False)
    _transcript(tmp_path / "t", OLD, 3)
    assert we._main(["select-walk", "--top", "10"]) == 3  # the stubbed ranking was reached
    out, err = capsys.readouterr()
    assert "walk reached" in err and we.ROTATE_MARK not in err and walk_env == []


def test_select_walk_below_the_threshold_walks_as_before(tmp_path, walk_env, capsys):
    _session(tmp_path)
    _transcript(tmp_path / "t", OLD, 1)
    assert we._main(["select-walk", "--top", "10"]) == 3
    assert walk_env == [] and we.ROTATE_MARK not in capsys.readouterr().err


HELD_ROW = {"goal_id": "g-1", "source": "world", "claimed_at": "2026-11-29T07:02:45"}


def test_select_walk_that_hands_back_an_unmoved_goal_does_not_rotate(tmp_path, walk_env, monkeypatch,
                                                                     capsys):
    # The held-progress hand-back asks the Body for one line of what it found before anything
    # else; arming the rotation in the same walk told it to end the turn, so the line was lost.
    _session(tmp_path)
    _transcript(tmp_path / "t", OLD, 7)
    monkeypatch.setattr(we, "held_claims", lambda sid: [dict(HELD_ROW)])
    monkeypatch.setattr(we, "hand_back_reducer_only", lambda held, sid: (held, []))
    monkeypatch.setattr(we, "hand_back_unmoved", lambda held, sid, agent: ([], ["g-1"]))
    assert we._main(["select-walk", "--top", "10"]) == 3  # the stubbed ranking was reached
    out, err = capsys.readouterr()
    assert "walk reached" in err and we.ROTATE_MARK not in err and walk_env == []


def test_select_walk_that_hands_back_a_reducer_only_goal_still_rotates(tmp_path, walk_env, monkeypatch,
                                                                      capsys):
    # A role hand-back asks for nothing, so the boundary it leaves rotates as before.
    _session(tmp_path)
    _transcript(tmp_path / "t", OLD, 3)
    monkeypatch.setattr(we, "held_claims", lambda sid: [dict(HELD_ROW)])
    monkeypatch.setattr(we, "hand_back_reducer_only", lambda held, sid: ([], ["g-1"]))

    def _not_reached(held, sid, agent):
        raise AssertionError("nothing is left held, so the unmoved check has nothing to judge")
    monkeypatch.setattr(we, "hand_back_unmoved", _not_reached)
    assert we._main(["select-walk", "--top", "10"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == [] and we.ROTATE_MARK in err
    assert walk_env == [(AGENT, OLD, tmp_path / "agents" / AGENT / "sessions" / OLD, 3)]


def test_claim_top_passes_the_rotate_line_on(monkeypatch, capsys):
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, "[]\n", f"{we.ROTATE_MARK}: end this turn now\n"))
    assert we.claim_top(10, AGENT, OLD) == 1
    assert capsys.readouterr().out.strip().endswith(
        "end this turn now, claim nothing and do not park")
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, "[]\n", "census line\n"))
    assert we.claim_top(10, AGENT, OLD) == 1
    assert "NO-CLAIM the walk kept no row" in capsys.readouterr().out


def test_arm_rotation_writes_both_files_and_starts_the_helper(tmp_path):
    d = _session(tmp_path)
    helper = tmp_path / "helper.sh"
    helper.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$4/helper-args"\n', encoding="utf-8")
    helper.chmod(0o755)
    assert we.arm_rotation(AGENT, OLD, d, 2, helper=helper) is True
    assert (d / "body-closing").is_file() and json.loads((d / we.ROTATE_ARMED_FILENAME).read_text())["compactions"] == 2
    t_end = time.time() + 10
    while not (d / "helper-args").exists() and time.time() < t_end:
        time.sleep(0.05)
    assert (d / "helper-args").read_text().split() == [AGENT, OLD, "2", str(d)]


def test_arm_rotation_undoes_both_files_when_the_helper_cannot_start(tmp_path, monkeypatch, capsys):
    d = _session(tmp_path)

    def _fail(*a, **k):
        raise OSError("no fork")
    monkeypatch.setattr(we.subprocess, "Popen", _fail)
    assert we.arm_rotation(AGENT, OLD, d, 2) is False
    assert not (d / "body-closing").exists() and not (d / we.ROTATE_ARMED_FILENAME).exists()
    assert "walking as before" in capsys.readouterr().err


# -- (4) worker-rotate.sh against a fake harness ---------------------------------------

FAKE_ZC = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, time
st, old, new = os.environ["FAKE_STATUS_DIR"], os.environ["FAKE_OLD"], os.environ["FAKE_NEW"]
with open(os.environ["FAKE_ZC_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
with open(os.environ["FAKE_ZC_LOG"], encoding="utf-8") as f:
    clears = sum(1 for x in f if json.loads(x)[0] == "say" and json.loads(x)[-1] == "/clear")
if sys.argv[1] == "say" and sys.argv[-1] == "/clear" and os.environ.get("FAKE_STOP_ON_CLEAR"):
    open(os.environ["FAKE_STOP_ON_CLEAR"], "w").close()  # an operator stop lands while it waits
if sys.argv[1] == "interrupt" and os.environ.get("FAKE_INTERRUPT_WORKS") == "1":
    with open(os.path.join(st, old + ".json"), "w") as f:
        json.dump({"session": old, "state": "idle"}, f)
if sys.argv[1] == "interrupt" and os.environ.get("FAKE_INTERRUPT_STALES"):
    # The interrupt cancels a turn before its first step: the status stays at working with
    # nothing done, the REPL is idle, and the turn's .busy is never refreshed again ("old":
    # last refreshed long ago; "fresh": refreshed just now, so it goes stale only later).
    with open(os.path.join(st, old + ".json"), "w") as f:
        json.dump({"session": old, "state": "working", "pid": 4242, "call": None, "tool": None,
                   "turn": {"model_calls": 0, "tool_calls": 0}}, f)
    busy = os.path.join(os.environ["FAKE_ROOT"], ".busy")
    with open(busy, "w") as f:
        json.dump({"pid": 4242, "session": old}, f)
    if os.environ["FAKE_INTERRUPT_STALES"] == "old":
        os.utime(busy, (time.time() - 300, time.time() - 300))
if sys.argv[1] == "say" and sys.argv[-1] == "/clear" and clears <= int(os.environ.get("FAKE_CLEAR_TAKEN", "0")):
    # A turn that starts as the /clear arrives takes it from the inbox and starts no session
    # (rb-100868): the Body reads busy on its old session, then idle again once that turn ends.
    sp = os.path.join(st, old + ".json")
    with open(sp, "w") as f:
        json.dump({"session": old, "state": "model_call"}, f)
    subprocess.Popen([sys.executable, "-c", "import json, sys, time; time.sleep(float(sys.argv[2])); "
                      "json.dump({'session': sys.argv[3], 'state': 'idle'}, open(sys.argv[1], 'w'))",
                      sp, os.environ.get("FAKE_TURN_SECS", "0.3"), old],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
elif sys.argv[1] == "say" and sys.argv[-1] == "/clear" and os.environ.get("FAKE_CLEAR_WORKS", "1") == "1":
    p = os.path.join(st, new + ".json")
    with open(p, "w") as f:
        json.dump({"session": new, "state": "idle"}, f)
    t = time.time() + 5
    os.utime(p, (t, t))
'''
FAKE_BM = r'''import os, sys
open(os.environ["FAKE_BM_LOG"], "a").write(" ".join(sys.argv[1:]) + "\n")
p = os.path.join(os.environ["FAKE_SDIR"], "body-closing")
if os.path.exists(p):
    os.remove(p)
print("marked")
'''
FAKE_IF = 'print("cleared")\n'


def _harness(tmp_path, state="idle", sentinel=True, live=OLD):
    root = tmp_path / "root"
    (root / "core" / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "worker-rotate.sh", root / "core" / "scripts" / "worker-rotate.sh")
    (root / "core" / "scripts" / "body-manifest.py").write_text(FAKE_BM, encoding="utf-8")
    (root / "core" / "scripts" / "worker_close_in_flight_clear.py").write_text(FAKE_IF, encoding="utf-8")
    sdir = root / "agents" / AGENT / "sessions" / OLD
    sdir.mkdir(parents=True)
    for name in (we.ROTATE_TRIAL_FILENAME, we.ROTATE_ARMED_FILENAME) + (("body-closing",) if sentinel else ()):
        (sdir / name).write_text("", encoding="utf-8")
    status = tmp_path / "status"
    status.mkdir()
    sp = status / f"{live}.json"
    sp.write_text(json.dumps({"session": live, "state": state}), encoding="utf-8")
    os.utime(sp, (time.time() - 60, time.time() - 60))
    zc = tmp_path / "zakcode"
    zc.write_text(FAKE_ZC, encoding="utf-8")
    zc.chmod(0o755)
    env = dict(os.environ, ZAKCODE_BIN=str(zc), ZAKCODE_STATUS_DIR=str(status),
               ZAKCODE_SAY_LEDGER=str(tmp_path / "ledger.jsonl"), WORKER_ROTATE_NAP="0.05",
               WORKER_ROTATE_GRACE="0", WORKER_ROTATE_REINTERRUPT="1", WORKER_ROTATE_SETTLE="0",
               WORKER_ROTATE_OFFWAIT="1",
               WORKER_ROTATE_PY=sys.executable, FAKE_STATUS_DIR=str(status), FAKE_OLD=OLD,
               FAKE_NEW=NEW, FAKE_ZC_LOG=str(tmp_path / "zc.log"), FAKE_BM_LOG=str(tmp_path / "bm.log"),
               FAKE_SDIR=str(sdir), FAKE_ROOT=str(root),
               # Git Bash rewrites a "/"-leading argument it passes to a non-MSYS program, and
               # the fake runs under python.exe, so "/clear" arrived as "C:/Program Files/Git/clear"
               # and four tests were red on every Windows box. The real zakcode is Linux-only,
               # where nothing rewrites. Exempt that one argument only: MSYS_NO_PATHCONV=1 would
               # also stop the /c/... -> C:/... rewrite the helper's "$PY" <script path> relies on.
               MSYS2_ARG_CONV_EXCL="/clear")
    return root, sdir, env


def _rotate(root, sdir, env, n="2"):
    return subprocess.run([BASH, (root / "core" / "scripts" / "worker-rotate.sh").as_posix(), AGENT, OLD, n,
                           sdir.as_posix()], env=env, capture_output=True, text=True, timeout=120)


def _calls(tmp_path):
    p = tmp_path / "zc.log"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_helper_rotates_an_idle_session(tmp_path):
    root, sdir, env = _harness(tmp_path)
    proc = _rotate(root, sdir, env)
    assert proc.returncode == 0, proc.stderr + (sdir / "rotate.log").read_text()
    says = [c[-1] for c in _calls(tmp_path) if c[0] == "say"]
    assert says[0] == "/clear" and len(says) == 2
    assert "start-join-worker.sh --agent testagent" in says[1] and "Skill(worker-loop)" in says[1]
    assert 'echo "JOIN_RC=$?"' in says[1] and f"agents/{AGENT}/sessions/$MIND_SID/body-manifest.yaml" in says[1]
    new_dir = sdir.parent / NEW
    assert (new_dir / we.ROTATE_TRIAL_FILENAME).is_file()
    assert (new_dir / "rotated-from").read_text().split() == [OLD, "compactions=2"]
    assert "close-body-on-genuine --sid " + OLD in (tmp_path / "bm.log").read_text()
    assert "DONE" in (sdir / "rotate.log").read_text()


def test_the_join_note_never_sends_a_worker_to_start(tmp_path):
    """A rotated worker that finds no live reducer (CW0) arms a wake and joins again later: /start
    on a worker box runs the reducer's branch before any join step. Until 2026-11-29 this note
    told the Body to run /start there (g-353-13568's rotation, never trialled before the fix)."""
    root, sdir, env = _harness(tmp_path)
    proc = _rotate(root, sdir, env)
    assert proc.returncode == 0, proc.stderr + (sdir / "rotate.log").read_text()
    note = [c[-1] for c in _calls(tmp_path) if c[0] == "say"][1]
    assert "run /start" not in note.replace("do not run /start", ""), note
    assert "step=CW0 (no live reducer), do not run /start" in note and "arm a 30-minute wake" in note


def test_helper_skips_the_close_when_the_stop_hook_did_it(tmp_path):
    root, sdir, env = _harness(tmp_path, sentinel=False)
    assert _rotate(root, sdir, env).returncode == 0
    assert not (tmp_path / "bm.log").exists()
    assert "the stop hook closed the session" in (sdir / "rotate.log").read_text()


def test_helper_interrupts_a_busy_turn_after_the_grace(tmp_path):
    root, sdir, env = _harness(tmp_path, state="model_call")
    env["FAKE_INTERRUPT_WORKS"] = "1"
    assert _rotate(root, sdir, env).returncode == 0
    assert [c[0] for c in _calls(tmp_path)][:2] == ["interrupt", "say"]


def test_helper_calls_itself_off_when_the_turn_never_ends(tmp_path):
    root, sdir, env = _harness(tmp_path, state="model_call")
    assert _rotate(root, sdir, env).returncode == 3
    assert [c[0] for c in _calls(tmp_path)] == ["interrupt"] * 3  # nothing said
    assert not (sdir / "body-closing").exists() and not (sdir / we.ROTATE_ARMED_FILENAME).exists()
    assert (sdir / we.ROTATE_FAILED_FILENAME).is_file()


def test_helper_never_says_over_a_pending_say(tmp_path):
    root, sdir, env = _harness(tmp_path)
    (root / ".say").write_text("an operator note", encoding="utf-8")
    assert _rotate(root, sdir, env).returncode == 5
    assert [c for c in _calls(tmp_path) if c[0] == "say"] == []


@pytest.mark.parametrize("case", ["changed", "stopped"])
def test_helper_does_nothing_when_the_session_changed_or_was_stopped(tmp_path, case):
    root, sdir, env = _harness(tmp_path, live=NEW if case == "changed" else OLD)
    if case == "stopped":
        (sdir / "stop-requested").write_text("", encoding="utf-8")
    assert _rotate(root, sdir, env).returncode == 0
    assert _calls(tmp_path) == [] and not (sdir / we.ROTATE_ARMED_FILENAME).exists()


def test_helper_halts_when_no_new_session_starts(tmp_path):
    root, sdir, env = _harness(tmp_path)
    env.update(FAKE_CLEAR_WORKS="0", WORKER_ROTATE_NAP="0.01", WORKER_ROTATE_RESAY="0",
               WORKER_ROTATE_MAXCLEAR="3", WORKER_ROTATE_CLEARWAIT="2")
    assert _rotate(root, sdir, env).returncode == 4
    says = [c[-1] for c in _calls(tmp_path) if c[0] == "say"]
    assert says == ["/clear"] * 3  # said again while the Body idles, up to the cap, never the note
    assert "HALT no new session 2s after the first /clear (3 said)" in (sdir / "rotate.log").read_text()


def test_a_clear_a_turn_took_is_said_again_once_the_body_is_idle(tmp_path):
    """A /clear that reaches the inbox as a turn starts is taken by that turn and starts no
    session (rb-100868). Two /clears taken that way: the helper says it again each time the Body
    is back at its idle prompt, and the third starts the new session. Before 2026-12-04 the helper
    said it once more only if the Body read idle in the last 3 min of a 5 min wait, then gave up
    (exit 4)."""
    root, sdir, env = _harness(tmp_path)
    env.update(FAKE_CLEAR_TAKEN="2", FAKE_TURN_SECS="0.3", WORKER_ROTATE_RESAY="0",
               WORKER_ROTATE_CLEARWAIT="60")
    proc = _rotate(root, sdir, env)
    log = (sdir / "rotate.log").read_text()
    assert proc.returncode == 0, proc.stderr + log
    says = [c[-1] for c in _calls(tmp_path) if c[0] == "say"]
    assert says[:3] == ["/clear"] * 3 and len(says) == 4 and "start-join-worker.sh" in says[3]
    assert "said /clear again (3 of 5, state idle)" in log and "DONE" in log
    assert (sdir.parent / NEW / we.ROTATE_TRIAL_FILENAME).is_file()


def test_no_clear_is_said_after_an_operator_stops_the_closed_session(tmp_path):
    """The wait for the new session can last an hour now, so an operator stop armed for the old
    session in that time ends it: no further /clear, exit 0, as step 1 does for a stop."""
    root, sdir, env = _harness(tmp_path)
    # The stop must land after step 1 (which would see it first): the fake drops it in at /clear.
    env.update(FAKE_CLEAR_WORKS="0", WORKER_ROTATE_RESAY="0", WORKER_ROTATE_CLEARWAIT="60",
               FAKE_STOP_ON_CLEAR=str(sdir / "stop-requested"))
    proc = _rotate(root, sdir, env)
    log = (sdir / "rotate.log").read_text()
    assert proc.returncode == 0, proc.stderr + log
    assert [c[-1] for c in _calls(tmp_path) if c[0] == "say"] == ["/clear"]
    assert "no more /clear" in log and not (sdir / we.ROTATE_ARMED_FILENAME).exists()


# -- (5) idle-stale: a turn cancelled before its first step ------------------------------

STALE_STATUS = {"session": OLD, "state": "working", "pid": 4242, "call": None, "tool": None,
                "turn": {"model_calls": 0, "tool_calls": 0}}


def _stale_body(tmp_path, root, status=None, busy_pid=4242, busy_age=300.0, busy=True):
    """The status file and .busy marker a Body leaves when an interrupt cancels its turn before the
    turn's first step (two Bodies, 11:47Z and 15:04Z 11-30): working, nothing done this turn, and
    the turn's own marker last refreshed ``busy_age`` seconds ago."""
    sp = tmp_path / "status" / f"{OLD}.json"
    sp.write_text(json.dumps(status if status is not None else STALE_STATUS), encoding="utf-8")
    os.utime(sp, (time.time() - 60, time.time() - 60))
    if busy:
        bp = root / ".busy"
        bp.write_text(json.dumps({"pid": busy_pid, "session": OLD}), encoding="utf-8")
        os.utime(bp, (time.time() - busy_age, time.time() - busy_age))


def test_helper_takes_an_idle_stale_body_as_idle(tmp_path):
    root, sdir, env = _harness(tmp_path)
    _stale_body(tmp_path, root)
    proc = _rotate(root, sdir, env)
    assert proc.returncode == 0, proc.stderr + (sdir / "rotate.log").read_text()
    calls = _calls(tmp_path)
    assert [c[0] for c in calls if c[0] == "interrupt"] == [], "an idle REPL needs no interrupt"
    assert [c[-1] for c in calls if c[0] == "say"][0] == "/clear"
    assert "idle-stale" in (sdir / "rotate.log").read_text()


@pytest.mark.parametrize("change", [
    {"busy_age": 10.0},                                     # refreshed 10 s ago: a turn is running
    {"busy_pid": 999},                                      # another process's marker
    {"busy": False},                                        # no marker to judge by
    {"status": {**STALE_STATUS, "turn": {"model_calls": 1, "tool_calls": 0}}},  # it made a call
    {"status": {**STALE_STATUS, "tool": {"name": "Bash"}}},  # a tool is running
    {"status": {**STALE_STATUS, "pid": None}},              # no pid to match
], ids=["fresh-busy", "foreign-busy", "no-busy", "made-a-call", "in-a-tool", "no-pid"])
def test_anything_less_than_idle_stale_is_still_a_running_turn(tmp_path, change):
    root, sdir, env = _harness(tmp_path)
    _stale_body(tmp_path, root, **change)
    assert _rotate(root, sdir, env).returncode == 3, "interrupted, never ended, called off"
    assert [c[0] for c in _calls(tmp_path)] == ["interrupt"] * 3
    assert "idle-stale" not in (sdir / "rotate.log").read_text()


def test_an_interrupt_that_cancels_the_turn_before_its_first_step_still_rotates(tmp_path):
    """The 11-30 incident: the interrupt ends the turn's work but the status keeps saying working.
    The helper used to interrupt twice more and call itself off; it now rotates the Body."""
    root, sdir, env = _harness(tmp_path, state="model_call")
    env["FAKE_INTERRUPT_STALES"] = "old"
    proc = _rotate(root, sdir, env)
    assert proc.returncode == 0, proc.stderr + (sdir / "rotate.log").read_text()
    assert [c[0] for c in _calls(tmp_path)][:2] == ["interrupt", "say"]
    assert not (sdir / we.ROTATE_FAILED_FILENAME).exists()
    assert "DONE" in (sdir / "rotate.log").read_text()


def test_the_call_off_waits_until_a_leaked_marker_can_read_stale(tmp_path):
    """Each interrupt leaves a marker refreshed just then, so the Body reads idle-stale only
    WORKER_ROTATE_STALE s after the last one. Calling off REINTERRUPT s after the third interrupt
    (the old timing) gave up before that; the call-off now waits OFFWAIT s."""
    root, sdir, env = _harness(tmp_path, state="model_call")
    env.update(FAKE_INTERRUPT_STALES="fresh", WORKER_ROTATE_STALE="2", WORKER_ROTATE_OFFWAIT="4")
    proc = _rotate(root, sdir, env)
    assert proc.returncode == 0, proc.stderr + (sdir / "rotate.log").read_text()
    assert [c[0] for c in _calls(tmp_path)].count("interrupt") == 3
    assert "idle-stale" in (sdir / "rotate.log").read_text()
