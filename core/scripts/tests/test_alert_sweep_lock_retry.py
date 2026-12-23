""": alert-sweep.py file_goal retries the daemon's lock-acquire
write_failed refusal after a backoff, and retries NOTHING else.

The script is a top-level sweep (it reads its whole env contract and runs at
import), so the test extracts the file_goal block and its constants from the
source text and executes them against a stubbed subprocess.run. The extraction
is line-range based on stable anchors (the _FILE_RETRY_BACKOFF_S constant and
the first top-level def after file_goal), so a reflow of the surrounding code
cannot silently change what is tested.

Pinned behaviours:
  1. a 500 {"error":"write_failed","detail":"Could not acquire lock: ..."} is
     retried after the backoff, and a later success files the goal;
  2. the retry is BOUNDED (len(schedule)+1 attempts) and a persistent lock
     refusal surfaces as an error, never an infinite loop;
  3. subprocess.TimeoutExpired is NEVER retried (the orphan class of
     g-115-15629: the call can land after the client died);
  4. a non-lock failure (e.g. a gate refusal) is not retried either;
  5. the retry counter is reported (lock_retries in the summary shape).
"""

import json
import re
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _world_scripts_dir():
    sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))
    try:
        from _paths import WORLD_DIR  # noqa: PLC0415
    finally:
        sys.path.pop(0)
    if not WORLD_DIR:
        pytest.skip("world/ is external; no world scripts on this box")
    d = Path(WORLD_DIR) / "scripts"
    if not d.is_dir():
        pytest.skip("world/scripts absent")
    return d


def _extract_file_goal(src):
    """Return (constants_block, file_goal_block) from alert-sweep.py source.

    Anchors: the constants start at the `_FILE_RETRY_BACKOFF_S` definition line
    and run to the `def file_goal(` line; file_goal runs to the first top-level
    `def ` after it (currently `def short(`).
    """
    lines = src.split("\n")
    start = next(i for i, ln in enumerate(lines)
                 if ln.startswith("_FILE_RETRY_BACKOFF_S"))
    fg = next(i for i, ln in enumerate(lines) if ln.startswith("def file_goal("))
    end = next(i for i, ln in enumerate(lines[fg + 1:], fg + 1)
               if re.match(r"^(def |class )", ln))
    return "\n".join(lines[start:fg]), "\n".join(lines[fg:end])


def _load_file_goal(monkeypatch, backoff_env=None, tmp_path=None):
    """Build a namespace holding file_goal wired to a stub subprocess.run."""
    d = _world_scripts_dir()
    script = d / "alert-sweep.py"
    if not script.is_file():
        # : the scoped CI clone seeds a THROWAWAY world whose
        # scripts/ holds no alert-sweep.py, so the loader cannot extract
        # file_goal from it. Skip with a stated reason rather than
        # FileNotFoundError; on a configured checkout the script exists and
        # every test below runs unchanged.
        pytest.skip(
            f"world store at {d} holds no alert-sweep.py "
            "(seeded throwaway world); the file_goal loader has nothing to extract"
        )
    src = script.read_text(encoding="utf-8")
    const_block, fg_block = _extract_file_goal(src)

    calls = []          # every run_add invocation (the add-goal script)
    queries = []        # every aspirations-query.sh invocation (recovery polls)
    sleeps = []         # every time.sleep argument
    state = {"script": None, "fail": None}  # what to return next

    def fake_run(argv, **kwargs):
        if "aspirations-query.sh" in " ".join(argv):
            queries.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="[]", stderr="")
        calls.append(argv)
        if state["fail"] is None:
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"id": "g-test-0001"}), stderr="")
        kind, detail = state["fail"]
        if kind == "timeout":
            raise subprocess.TimeoutExpired(cmd=argv, timeout=60)
        if kind == "write_failed":
            return subprocess.CompletedProcess(
                argv, 1, stdout="",
                stderr=json.dumps({"error": "write_failed", "detail": detail}))
        if kind == "gate":
            return subprocess.CompletedProcess(
                argv, 1, stdout="",
                stderr=json.dumps({"error": "goal_duplication_blocked",
                                   "gate_output": {"checks": []}}))
        raise AssertionError(kind)

    fake_time = types.SimpleNamespace(
        sleep=lambda s: sleeps.append(s), monotonic=time.monotonic)
    ns = {
        "__name__": "alert_sweep_file_goal_ut",
        "json": json,
        "subprocess": types.SimpleNamespace(
            run=fake_run,
            TimeoutExpired=subprocess.TimeoutExpired,
            CompletedProcess=subprocess.CompletedProcess),
        "time": fake_time,
        "os": __import__("os"),
        "re": re,
        "datetime": __import__("datetime"),
        "Path": Path,
        "project_root": tmp_path or REPO_ROOT,
        "bash_bin": "/bin/bash",
    }
    exec(compile(const_block, "alert-sweep-constants", "exec"), ns)
    exec(compile(fg_block, "alert-sweep-file_goal", "exec"), ns)
    if backoff_env is not None:
        # The schedule is parsed at module level in the real script; the test
        # sets the module global directly (the env seam is parsed elsewhere).
        ns["_FILE_RETRY_BACKOFF_S"] = tuple(
            max(0.0, float(x)) for x in backoff_env.split(",") if x.strip())
    ns["_calls"] = calls
    ns["_queries"] = queries
    ns["_sleeps"] = sleeps
    ns["_state"] = state
    return ns


def test_lock_write_failed_is_retried_and_files(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="0.01,0.01", tmp_path=tmp_path)
    # Every attempt loses the lock; the schedule is the bound, so the error
    # surfaces after len(schedule)+1 attempts (retry IS bounded, no infinite
    # loop). A success-after-lock-loss is pinned in
    # test_lock_retry_success_after_backoff below.
    ns["_state"]["fail"] = ("write_failed",
                            "Could not acquire lock: acme-mind/world/aspirations.lock")
    gid, err, refusal = ns["file_goal"]("asp-115", {"title": "t", "priority": "HIGH"})
    assert gid is None
    assert len(ns["_calls"]) == 3  # 1 initial + 2 retry attempts
    assert ns["_sleeps"] == [0.01, 0.01]
    assert ns["_lock_retries_total"] == 2


def test_lock_retry_success_after_backoff(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="0.01,0.01", tmp_path=tmp_path)
    # First attempt loses the lock; the second files.
    real_run = ns["subprocess"].run
    n = {"i": 0}
    calls = ns["_calls"]

    def scripted(argv, **kwargs):
        n["i"] += 1
        calls.append(argv)
        if n["i"] == 1:
            return subprocess.CompletedProcess(
                argv, 1, stdout="",
                stderr=json.dumps({"error": "write_failed",
                                   "detail": "Could not acquire lock: acme-mind/world/aspirations.lock"}))
        return subprocess.CompletedProcess(argv, 0,
                                           stdout=json.dumps({"id": "g-test-0002"}),
                                           stderr="")

    ns["subprocess"].run = scripted
    gid, err, refusal = ns["file_goal"]("asp-115", {"title": "t", "priority": "HIGH"})
    assert gid == "g-test-0002"
    assert err is None and refusal is None
    assert len(calls) == 2
    assert ns["_sleeps"] == [0.01]
    assert ns["_lock_retries_total"] == 1


def test_lock_retry_is_bounded_then_errors(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="0.01,0.01", tmp_path=tmp_path)
    ns["_state"]["fail"] = ("write_failed",
                            "Could not acquire lock: acme-mind/world/aspirations.lock")
    gid, err, refusal = ns["file_goal"]("asp-115", {"title": "t", "priority": "HIGH"})
    assert gid is None
    # Bounded: 1 initial + 2 retry attempts, then the error surfaces.
    assert len(ns["_calls"]) == 3
    assert err and "write_failed" in err
    assert refusal is None


def test_timeout_expired_is_never_retried(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="0.01,0.01", tmp_path=tmp_path)
    ns["_state"]["fail"] = ("timeout", None)
    # : a TimeoutExpired is the ORPHAN class. The add is NEVER
    # re-run (a retry double-files); instead the goal is polled for by its
    # origin_signal. With no origin_signal in the body there is nothing to
    # poll, so the TimeoutExpired still propagates — but with exactly ONE add
    # call and NO recovery query, proving the add was not retried.
    with pytest.raises(subprocess.TimeoutExpired):
        ns["file_goal"]("asp-115", {"title": "t", "priority": "HIGH"})
    assert len(ns["_calls"]) == 1
    assert ns["_queries"] == []
    assert ns["_sleeps"] == []


def test_timeout_expired_recovers_landed_goal(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="0.01,0.01", tmp_path=tmp_path)
    ns["_state"]["fail"] = ("timeout", None)
    # The add timed out but the goal landed. The first recovery poll answers
    # the row; file_goal returns its id so the caller writes the ledger row.
    # The add is NOT re-run: exactly one add call, then one query.
    landed = [{"goal_id": "g-orphan-0001", "asp_id": "asp-115",
               "source": "world", "status": "pending", "title": "t"}]
    real_run = ns["subprocess"].run

    def scripted(argv, **kwargs):
        if "aspirations-query.sh" in " ".join(argv):
            ns["_queries"].append(argv)
            return subprocess.CompletedProcess(argv, 0,
                                               stdout=json.dumps(landed), stderr="")
        ns["_calls"].append(argv)
        raise subprocess.TimeoutExpired(cmd=argv, timeout=60)

    ns["subprocess"].run = scripted
    ns["_TIMEOUT_RECOVERY_WINDOW_S"] = 0.0  # one poll, then stop
    gid, err, refusal = ns["file_goal"](
        "asp-115", {"title": "t", "priority": "HIGH",
                    "origin_signal": "alert-email:abc123"})
    assert gid == "g-orphan-0001"
    assert err is None and refusal is None
    assert len(ns["_calls"]) == 1          # add NOT retried
    assert len(ns["_queries"]) >= 1       # recovery polled


def test_timeout_expired_window_expires_then_reraises(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="0.01,0.01", tmp_path=tmp_path)
    ns["_state"]["fail"] = ("timeout", None)
    # The goal never lands. The default stub answers [] for every poll, so the
    # window expires and the TimeoutExpired propagates (nothing landed, nothing
    # to recover). The add is still never re-run.
    ns["_TIMEOUT_RECOVERY_WINDOW_S"] = 0.0
    ns["_TIMEOUT_RECOVERY_INTERVAL_S"] = 0.0
    with pytest.raises(subprocess.TimeoutExpired):
        ns["file_goal"]("asp-115", {"title": "t", "priority": "HIGH",
                                    "origin_signal": "alert-email:abc123"})
    assert len(ns["_calls"]) == 1          # add NOT retried
    assert ns["_queries"]                  # but the poll DID run


def test_non_lock_failure_is_not_retried(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="0.01,0.01", tmp_path=tmp_path)
    ns["_state"]["fail"] = ("gate", None)
    gid, err, refusal = ns["file_goal"]("asp-115", {"title": "t", "priority": "HIGH"})
    # The dup-gate refusal path runs once (no --override-duplication retry for
    # a checks:[] block, which is the structural-overlap shape: one override
    # retry, then the error). No LOCK retry was added on top of it.
    assert gid is None
    assert len(ns["_calls"]) == 2
    assert ns["_sleeps"] == []


def test_empty_backoff_disables_retry(monkeypatch, tmp_path):
    ns = _load_file_goal(monkeypatch, backoff_env="", tmp_path=tmp_path)
    ns["_state"]["fail"] = ("write_failed",
                            "Could not acquire lock: acme-mind/world/aspirations.lock")
    gid, err, refusal = ns["file_goal"]("asp-115", {"title": "t", "priority": "HIGH"})
    assert gid is None
    assert len(ns["_calls"]) == 1  # no retry at all
    assert ns["_sleeps"] == []