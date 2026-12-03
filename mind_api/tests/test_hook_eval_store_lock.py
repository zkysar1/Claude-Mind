"""POST /v1/hooks/eval never queues behind the goal-store write lock, for every served pair ( u26, outcome 4).

echo-654 (plan A1, 2026-10-14): the daemon held the world goal-store write lock for 102.5 s, and every request that needed
that lock waited as long as the hold. The plan's fast lane says this endpoint must never be one of them: a hook that waits
is a tool call that waits, and the caller gives up after 2 s (`curl --max-time 2` in _hook_eval.sh) and runs the hook script
itself, so a handler still queued at that point writes a second time.

test_hooks_eval.py pins that for the one pair served when it was written (presence-tick PreToolUse). Three pairs came
later and two of them WRITE: presence-tick PostToolUse appends to the presence store and the changelog, and
context-reads-record PostToolUse writes the session's tracker. This file asks the question of every served pair, through
the real handlers, against the two locks a long goal-store write holds: the store's own and the changelog's (the write
pipeline appends the changelog while it holds the store).

  1. The hold is real. A holder takes file_locks.locked(path), the primitive every goal-store writer takes, and PARKED real
     writers queue behind it. The daemon's own write_path_status() must report the hold and the queue before any call is
     made: a lock nobody waits on proves nothing (guard-2903).
  2. Every pair is called with its real handler and must answer as it does with nothing held (same status, same effect on
     the world) inside the client's deadline. The control test runs each case with every lock free, so "no effect" cannot
     be two empty worlds that match by accident.
  3. A call that has not answered by the deadline is a hook that queued. The client times out there and the holder is
     released at once, so a handler that takes the lock fails this file in seconds and does not hang the run (guard-6057).
  4. A pair that is served without a case here fails test_every_served_pair_has_a_case, so the next hook converted
     (retrieval-pulse, skill-gate, ...) arrives with the proof that it does not queue.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import socket
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from mind_api.src import file_locks  # noqa: E402
from mind_api.src.endpoints import hooks_eval as he  # noqa: E402

AGENT = "alpha"
SID = "sid-store-lock-0001"
DEADLINE_S = 2.0       # the client's `curl --max-time`; test_the_deadline_is_the_clients keeps the two together
HOLD_S = 30.0          # how long a holder waits for its release; a call that has not answered by DEADLINE_S queued
PARKED = 6             # real writers queued behind the holder


# --- the staged world --------------------------------------------------------------------------------------

@pytest.fixture
def lane(running_daemon, monkeypatch):
    """The worker session bound under the daemon's project root, the tick captured, a file the recorder can track."""
    root, port = running_daemon
    calls: list = []
    monkeypatch.setattr(importlib.import_module("_shared_tick"), "spawn_detached",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setenv("MIND_DIARY_SHARED_TICK_TEST", "1")   # the sanctioned opt-in: the spawn is captured, no tick runs
    adir = root / "agents" / AGENT
    (adir / "sessions" / SID).mkdir(parents=True)
    (adir / "sessions" / SID / "binding.yaml").write_text(f"agent: {AGENT}\n", encoding="utf-8")
    (adir / "session" / f"body-heartbeat-{SID}.json").write_text(json.dumps({"sid": SID}), encoding="utf-8")
    (adir / "session" / "running-session-id").write_text("sid-store-lock-reducer", encoding="utf-8")
    he._goal_ids.clear()
    target = root / "core" / "scripts" / "z.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x = 1\n", encoding="utf-8")
    return types.SimpleNamespace(root=root, port=port, world=root / "world", calls=calls, target=target)


def _tree(root: Path, name: str) -> dict:
    """{path: size} of every file under root/name: what a call leaves behind."""
    base = root / name
    return {p.relative_to(root).as_posix(): p.stat().st_size for p in sorted(base.rglob("*")) if p.is_file()}


def _envelope(hook_id: str, event: str, tool: str, **tool_input) -> dict:
    return {"v": 1, "agent": AGENT, "sid": SID, "cwd": "/work/repo", "event": event, "hook_id": hook_id,
            "payload": {"hook_event_name": event, "tool_name": tool, "session_id": SID, "tool_input": tool_input}}


def _plant_sidecar(lane) -> None:
    """The sidecar evolution-prepare.py leaves before an edit: its name is a hash of the resolved path."""
    key = hashlib.sha256(str(lane.target.resolve()).encode("utf-8")).hexdigest()[:6]
    (lane.root / "agents" / AGENT / "session" / f"pending-evolution-{key}.json").write_text("{}", encoding="utf-8")


def _plant_cursor(lane) -> None:
    """The cursor bash-edit-record keeps in the agent's session dir, a minute old: the lane's file is newer than it."""
    (lane.root / "agents" / AGENT / "session" / ".bash-edit-cursor").write_text(f"{int(time.time()) - 60}\n", encoding="utf-8")


@dataclass
class Case:
    pair: tuple                       # the (hook_id, event) key of he.HOOKS this case drives
    build: Callable                   # lane -> envelope (may stage inputs)
    status: int                       # what the daemon answers with every lock free
    probe: Callable                   # lane -> value that differs after the call exactly when the handler did its work
    effect: bool                      # whether the call changes that value


CASES = {
    "presence-tick/PreToolUse": Case(
        ("presence-tick", "PreToolUse"),
        lambda lane: _envelope("presence-tick", "PreToolUse", "Read"),
        200, lambda lane: len(lane.calls), True),
    "presence-tick/PostToolUse": Case(
        ("presence-tick", "PostToolUse"),
        lambda lane: _envelope("presence-tick", "PostToolUse", "Read", file_path=str(lane.target)),
        200, lambda lane: _tree(lane.root, "world/presence"), True),
    "evolution-record/PostToolUse": Case(
        ("evolution-record", "PostToolUse"),
        lambda lane: _envelope("evolution-record", "PostToolUse", "Edit", file_path=str(lane.target)),
        200, lambda lane: _tree(lane.root, "agents"), False),
    "evolution-record/PostToolUse+sidecar": Case(
        ("evolution-record", "PostToolUse"),
        lambda lane: (_plant_sidecar(lane), _envelope("evolution-record", "PostToolUse", "Edit",
                                                       file_path=str(lane.target)))[1],
        409, lambda lane: _tree(lane.root, "agents"), False),
    "context-reads-record/PostToolUse": Case(
        ("context-reads-record", "PostToolUse"),
        lambda lane: _envelope("context-reads-record", "PostToolUse", "Read", file_path=str(lane.target)),
        200, lambda lane: _tree(lane.root, "agents"), True),
    # a first call sets the agent's cursor; a call after a cursor that is a minute old walks the tree and appends a row for the
    # file the lane staged. Both write under agents/ and neither takes a goal-store lock.
    "bash-edit-record/PostToolUse": Case(
        ("bash-edit-record", "PostToolUse"),
        lambda lane: _envelope("bash-edit-record", "PostToolUse", "Bash", command="true"),
        200, lambda lane: _tree(lane.root, "agents"), True),
    "bash-edit-record/PostToolUse+cursor": Case(
        ("bash-edit-record", "PostToolUse"),
        lambda lane: (_plant_cursor(lane), _envelope("bash-edit-record", "PostToolUse", "Bash", command="true"))[1],
        200, lambda lane: _tree(lane.root, "agents"), True),
    # a scan of the lane's scripts (none) kept in memory: it reads and writes no file, and takes no lock
    "lock-symmetry-lint/PostToolUse": Case(
        ("lock-symmetry-lint", "PostToolUse"),
        lambda lane: _envelope("lock-symmetry-lint", "PostToolUse", "Edit", file_path=str(lane.target)),
        200, lambda lane: _tree(lane.root, "agents"), False),
    # reads the agent's team-state row and appends one line to its edit log for the lane's framework file: it takes no goal-store lock
    "tree-sync-check/PostToolUse": Case(
        ("tree-sync-check", "PostToolUse"),
        lambda lane: _envelope("tree-sync-check", "PostToolUse", "Edit", file_path=str(lane.target)),
        200, lambda lane: _tree(lane.root, "agents"), True),
    # a gate judged from the call alone reads no store, writes nothing and takes no lock ()
    **{f"{name}/PreToolUse": Case(
        (name, "PreToolUse"),
        lambda lane, name=name: _envelope(name, "PreToolUse", "Bash", command="ls"),
        200, lambda lane: _tree(lane.root, "agents"), False) for name in he._GATE_HOOKS},
}

# The two locks a long goal-store write holds: the store's own, and the changelog's (the write pipeline appends the
# changelog while it holds the store).
HELD = {"store": "aspirations.jsonl", "changelog": "changelog.jsonl"}

# The hooks whose handler declines a drive-letter or UNC file_path (409, the script takes the call): hooks_eval.py
# _evolution_record_post_tool, _context_reads_args and _tree_sync_check_post_tool. A native-Windows tmp path is one, so a case
# that expects the daemon to SERVE one of these has nothing to observe there: it is skipped with that reason, never passed.
PATH_GATED = frozenset({"evolution-record", "context-reads-record", "tree-sync-check"})


def _skip_if_declined_by_design(lane, case: Case) -> None:
    path = str(lane.target)
    if case.status == 200 and case.pair[0] in PATH_GATED and he._is_absolute_path(path) and not path.startswith("/"):
        pytest.skip("native-Windows path: this hook declines a drive-letter file_path by design (409), "
                    "so the daemon cannot serve the case here")


# --- the hold and the call ---------------------------------------------------------------------------------

@contextlib.contextmanager
def _held(path: Path):
    """file_locks.locked(path) held, PARKED real writers queued behind it, all released on exit."""
    taken, release, failures = threading.Event(), threading.Event(), []

    def hold():
        with file_locks.locked(path):
            taken.set()
            release.wait(HOLD_S)

    def write():
        try:
            with file_locks.locked(path):
                pass
        except BaseException as exc:             # a writer that cannot get in is a finding, not a pass
            failures.append(repr(exc))

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert taken.wait(5), "the holder never took the lock"
    writers = [threading.Thread(target=write, daemon=True) for _ in range(PARKED)]
    for t in writers:
        t.start()
    try:
        until = time.monotonic() + 5
        while file_locks.write_path_status()["blocked_writers"] < PARKED and time.monotonic() < until:
            time.sleep(0.01)
        status = file_locks.write_path_status()
        assert status["blocked_writers"] >= PARKED, f"control: the writers never queued: {status}"
        assert status["longest_hold_path"] == str(path.resolve()), f"control: the hold is on another path: {status}"
        yield
    finally:
        release.set()
        for t in [holder, *writers]:
            t.join(10)
    assert not failures, failures


def _call(port: int, env: dict):
    """(status, body, seconds). status is None when nothing answered within the client's deadline."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/hooks/eval", data=json.dumps(env).encode("utf-8"),
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", env["agent"])
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=DEADLINE_S) as resp:
            return resp.status, resp.read(), time.monotonic() - t0
    except urllib.error.HTTPError as e:
        return e.code, e.read(), time.monotonic() - t0
    except (TimeoutError, socket.timeout, urllib.error.URLError) as exc:
        return None, repr(exc).encode("utf-8"), time.monotonic() - t0


SCAN_S = 10.0          # how long bash-edit-record's scan may take after its reply; under HOLD_S, so a scan that waits for the held lock fails here


def _answer(lane, case: Case):
    """One call of the case: (status, body, seconds, whether the handler changed what the probe watches). bash-edit-record replies
    before its scan and finishes the work on a worker (g-386-03), so the probe waits for that worker first: a probe taken at the
    reply lists the directory, the worker writes its row and removes the pending file, and the probe then reads no change."""
    env = case.build(lane)
    before = case.probe(lane)
    status, body, seconds = _call(lane.port, env)
    assert he.drain_bash_edit_worker(SCAN_S), f"the bash-edit-record scan did not finish within {SCAN_S} s of the reply"
    return status, body, seconds, case.probe(lane) != before


# --- the tests ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", list(CASES))
def test_each_case_does_its_real_work_when_no_lock_is_held(lane, name):
    """The control: the harness SEES the effect when the handler does its work, so "the same effect" below is evidence."""
    case = CASES[name]
    _skip_if_declined_by_design(lane, case)
    status, body, _, changed = _answer(lane, case)
    assert status == case.status, (name, status, body)
    assert changed is case.effect, f"{name}: the probe {'did not move' if case.effect else 'moved'} on a free lock"


@pytest.mark.parametrize("held", list(HELD))
@pytest.mark.parametrize("name", list(CASES))
def test_a_served_pair_answers_inside_the_deadline_while_a_goal_store_lock_is_held(lane, name, held):
    case = CASES[name]
    _skip_if_declined_by_design(lane, case)
    with _held(lane.world / HELD[held]):
        status, body, seconds, changed = _answer(lane, case)
    assert status is not None, f"{name} queued behind the {held} lock: no answer within {DEADLINE_S} s ({body!r})"
    assert seconds < DEADLINE_S, f"{name} answered after {seconds:.2f} s behind the {held} lock"
    assert status == case.status, (name, held, status, body)
    assert changed is case.effect, f"{name}: with the {held} lock held the call {'did not do' if case.effect else 'did'} its work"


def test_a_writer_behind_the_hold_is_really_blocked(lane):
    """The control on the hold itself: a real goal-store writer with a deadline cannot get in while it is held, and gets in
    once it is released, so the calls above were made against a lock that blocks."""
    store = lane.world / HELD["store"]
    errors: list = []

    def writer():
        try:
            with file_locks.locked(store):
                pass
        except BaseException as exc:
            errors.append(repr(exc))

    with _held(store):
        probe = threading.Thread(target=writer, daemon=True)
        probe.start()
        probe.join(0.5)
        assert probe.is_alive(), "a writer got through a held goal-store lock"
    probe.join(10)
    assert not probe.is_alive() and not errors, errors


def test_every_served_pair_has_a_case():
    """Serving a pair is a decision with a proof behind it. A new key in HOOKS must arrive with a case above, which then
    runs against both locks; this fails until it does."""
    assert {case.pair for case in CASES.values()} == set(he.HOOKS)


def test_the_deadline_is_the_clients():
    text = (CORE_SCRIPTS / "_hook_eval.sh").read_text(encoding="utf-8")
    default = f'maxt="${{HOOK_EVAL_MAX_TIME_S:-{DEADLINE_S:g}}}"'
    assert default in text and f"|| maxt={DEADLINE_S:g}" in text and '--max-time "$maxt" ' in text, (
        "the client's deadline moved: revisit DEADLINE_S and he._LOCK_WAIT_S")
    # Only a gate launcher may stretch it (hook-tax stage 2): the handlers that wait on locks answer within DEADLINE_S.
    stretched = {p.stem for p in CORE_SCRIPTS.glob("*.sh")
                 if p.name != "_hook_eval.sh" and "HOOK_EVAL_MAX_TIME_S=" in p.read_text(encoding="utf-8")}
    assert stretched == set(he._GATE_HOOKS), sorted(stretched ^ set(he._GATE_HOOKS))


def test_the_bounded_waits_one_call_can_add_up_to_less_than_the_deadline():
    """presence-tick PostToolUse waits on four locks in turn at worst (the record's in-process and file lock, then the
    changelog's pair), each bounded by _LOCK_WAIT_S. A total past the deadline is the 'two records for one call' hazard
    the bound exists to prevent: the caller has run the script by then and the handler would still write."""
    assert 4 * he._LOCK_WAIT_S < DEADLINE_S
