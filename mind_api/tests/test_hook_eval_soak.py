"""The passive RSS soak sampler of POST /v1/hooks/eval ( u39, outcome 4).

daemon-rss-census.py measures the endpoint against a stand-in with ONE staged session and ONE target file, and says so: a
handler that kept something per distinct path or per session would not show. Production traffic varies both. The sampler is
the production half: the daemon's main loop calls hooks_eval.soak_sample() every few seconds, and about every SOAK_EVERY_S
that appends one row (pid, VmRSS, VmHWM, seconds since enabled, calls answered) to hook-eval-soak.jsonl in the runtime dir. A
week of those rows is what the slope is fitted from. What can go wrong, and what pins it:

  1. It writes where it must not. A test or a stand-in server that imports the module would put a pytest pid and its RSS in
     the live box's file. Hence opt-in: nothing is written, and nothing is counted, until enable_soak() is called, and the
     only caller is the daemon's __main__ (test_main_wires_the_sampler_fail_open reads the source).
  2. The number is wrong. VmRSS is parsed out of /proc/self/status by name, so a neighbouring RssAnon or VmRSS-like line cannot
     be taken for it; the row's keys are SOAK_FIELDS, the contract the report reads.
  3. The cadence is wrong. One row per SOAK_EVERY_S however often the loop calls, and the clock is the test's, so the interval
     is proved without waiting for it.
  4. The counts are wrong. They are the endpoint's own: every request, the 200s, the 409s and the 200s per hook, and the
     per-hook map is keyed by served hook ids only, so an instrument built to catch a leak cannot grow with garbage ids.
  5. The sampler hurts the thing it watches. A fault in it (no /proc, an unwritable directory, a raised exception) must not
     reach the daemon's loop or a hook's answer.

Every "nothing happened" assertion is paired with a control that proves the same harness DOES observe the thing when it
should (guard-2903): the disabled test ends with the enabled sampler writing, the throttle test with the next interval writing.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from mind_api.src.endpoints import hooks_eval as he  # noqa: E402

AGENT = "alpha"
SID = "sid-soak-0001"
MAIN = Path(__file__).resolve().parents[1] / "src" / "__main__.py"

# A /proc/self/status with the lines a parser can confuse: RssAnon sits between VmRSS and VmHWM's neighbours.
STATUS = ("Name:\tpython3\nVmPeak:\t 3000000 kB\nVmSize:\t 2900000 kB\nVmHWM:\t 2000000 kB\nVmRSS:\t 1500000 kB\n"
          "RssAnon:\t 1400000 kB\nRssFile:\t 99999 kB\nThreads:\t 34\n")


@pytest.fixture
def soak(tmp_path, monkeypatch):
    """The sampler aimed at a directory of its own, a /proc stand-in with known numbers, and a clock the test moves."""
    status = tmp_path / "status"
    status.write_text(STATUS, encoding="ascii")
    out = tmp_path / "runtime"
    out.mkdir()
    clock = {"t": 1000.0}
    monkeypatch.setattr(he, "_soak_dir", None)
    monkeypatch.setattr(he, "_soak_last", 0.0)
    monkeypatch.setattr(he, "_soak_t0", 0.0)
    monkeypatch.setattr(he, "_soak_calls", {"calls": 0, "served": 0, "declined": 0})
    monkeypatch.setattr(he, "_soak_by_hook", {})
    monkeypatch.setattr(he, "_soak_clock", lambda: clock["t"])
    monkeypatch.setattr(he, "_PROC_STATUS", str(status))
    return SimpleNamespace(dir=out, file=out / he.SOAK_FILE, clock=clock, status=status)


def _rows(s) -> list:
    return [json.loads(ln) for ln in s.file.read_text(encoding="ascii").splitlines()] if s.file.exists() else []


def _post(port: int, env: dict, agent: str = AGENT):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/hooks/eval", data=json.dumps(env).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _envelope(hook_id: str, target: str) -> dict:
    return {"v": 1, "agent": AGENT, "sid": SID, "cwd": "/work/repo", "event": "PostToolUse", "hook_id": hook_id,
            "payload": {"hook_event_name": "PostToolUse", "tool_name": "Write", "session_id": SID,
                        "tool_input": {"file_path": target}}}


# --- 1. opt-in ----------------------------------------------------------------------------------------------

def test_nothing_is_written_or_counted_until_enabled(soak, monkeypatch):
    reads: list = []
    real = he._soak_row
    monkeypatch.setattr(he, "_soak_row", lambda: (reads.append(1), real())[1])
    he._soak_note("calls")
    he._soak_note("served", "evolution-record")
    soak.clock["t"] += 10 * he.SOAK_EVERY_S
    he.soak_sample()
    assert not soak.file.exists()
    assert reads == []                                               # a disabled loop tick does not even read /proc
    assert he._soak_calls == {"calls": 0, "served": 0, "declined": 0} and he._soak_by_hook == {}
    # the control: the same calls on an enabled sampler are counted and the file appears
    he.enable_soak(soak.dir)
    he._soak_note("calls")
    he._soak_note("served", "evolution-record")
    assert soak.file.exists() and reads == [1]
    assert he._soak_calls == {"calls": 1, "served": 1, "declined": 0} and he._soak_by_hook == {"evolution-record": 1}


def test_enabling_starts_a_new_count(soak):
    he.enable_soak(soak.dir)
    he._soak_note("calls")
    he._soak_note("served", "tree-sync-check")
    he._soak_note("declined", "tree-sync-check")
    assert he._soak_calls == {"calls": 1, "served": 1, "declined": 1} and he._soak_by_hook == {"tree-sync-check": 1}
    he.enable_soak(soak.dir)
    assert he._soak_calls == {"calls": 0, "served": 0, "declined": 0} and he._soak_by_hook == {}
    assert [r["calls"] for r in _rows(soak)] == [0, 0]


# --- 2. the row ---------------------------------------------------------------------------------------------

def test_the_first_row_is_this_process_baseline(soak):
    he.enable_soak(soak.dir)
    (row,) = _rows(soak)
    assert tuple(row) == he.SOAK_FIELDS
    assert row["pid"] == os.getpid()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", row["ts"])
    assert (row["rss_kb"], row["hwm_kb"]) == (1500000, 2000000)       # VmRSS by name: not RssAnon, not VmSize
    assert (row["up_s"], row["calls"], row["served"], row["declined"], row["by_hook"]) == (0, 0, 0, 0, {})


@pytest.mark.skipif(not os.path.exists("/proc/self/status"), reason="no /proc on this platform")
def test_the_real_proc_gives_a_plausible_row(soak, monkeypatch):
    monkeypatch.setattr(he, "_PROC_STATUS", "/proc/self/status")
    he.enable_soak(soak.dir)
    (row,) = _rows(soak)
    assert row["rss_kb"] > 1000                                      # a python process is megabytes, not bytes or pages
    assert row["hwm_kb"] >= row["rss_kb"]


def test_no_proc_status_means_no_row_and_no_fault(soak, monkeypatch):
    monkeypatch.setattr(he, "_PROC_STATUS", str(soak.dir / "absent"))
    he.enable_soak(soak.dir)
    soak.clock["t"] += he.SOAK_EVERY_S
    he.soak_sample()
    assert not soak.file.exists()
    # the control: the same sampler, given a /proc that exists, writes
    monkeypatch.setattr(he, "_PROC_STATUS", str(soak.status))
    soak.clock["t"] += he.SOAK_EVERY_S
    he.soak_sample()
    assert len(_rows(soak)) == 1


def test_a_proc_without_vmrss_means_no_row(soak):
    soak.status.write_text("Name:\tpython3\nThreads:\t 34\n", encoding="ascii")
    he.enable_soak(soak.dir)
    assert not soak.file.exists()


# --- 3. the cadence -----------------------------------------------------------------------------------------

def test_one_row_per_interval_however_often_the_loop_calls(soak):
    he.enable_soak(soak.dir)
    for _ in range(59):                                              # the loop calls every 10 s; the interval is 300
        soak.clock["t"] += 5.0
        he.soak_sample()
    assert soak.clock["t"] - 1000.0 == 295.0 < he.SOAK_EVERY_S
    assert len(_rows(soak)) == 1                                     # 59 calls, none of them an interval after the baseline
    soak.clock["t"] += 5.0                                           # exactly SOAK_EVERY_S since the baseline: the interval has passed
    he.soak_sample()
    rows = _rows(soak)
    assert len(rows) == 2
    assert rows[1]["up_s"] == 300 == int(he.SOAK_EVERY_S)
    he.soak_sample()                                                 # the same instant again: no second row
    assert len(_rows(soak)) == 2


# --- 4. the counts ------------------------------------------------------------------------------------------

@pytest.fixture
def lane(running_daemon):
    root, port = running_daemon
    (root / "agents" / AGENT / "session").mkdir(parents=True, exist_ok=True)
    target = root / "work" / "x.txt"
    if he._is_absolute_path(str(target)) and not str(target).startswith("/"):
        pytest.skip("native-Windows path: evolution-record declines a drive-letter file_path by design (409), "
                    "so no call can be served on it here")
    return SimpleNamespace(root=root, port=port, target=str(target))


def test_counts_follow_the_endpoint(soak, lane):
    he.enable_soak(soak.dir)
    assert _post(lane.port, _envelope("evolution-record", lane.target))[0] == 200            # served: no sidecar to finalize
    key = hashlib.sha256(str(Path(lane.target).resolve()).encode("utf-8")).hexdigest()[:6]
    (lane.root / "agents" / AGENT / "session" / f"pending-evolution-{key}.json").write_text("{}", encoding="utf-8")
    assert _post(lane.port, _envelope("evolution-record", lane.target))[0] == 409            # declined: a sidecar to finalize
    assert _post(lane.port, _envelope("no-such-hook", lane.target))[0] == 404                # rejected: counted as a call only
    soak.clock["t"] += he.SOAK_EVERY_S
    he.soak_sample()
    first, last = _rows(soak)
    assert (first["calls"], first["served"], first["declined"], first["by_hook"]) == (0, 0, 0, {})   # the baseline: zeros
    assert (last["calls"], last["served"], last["declined"], last["by_hook"]) == (3, 1, 1, {"evolution-record": 1})


def test_the_per_hook_map_cannot_grow_with_unserved_ids(soak, lane):
    he.enable_soak(soak.dir)
    for n in range(30):
        assert _post(lane.port, _envelope(f"garbage-hook-{n}", lane.target))[0] == 404
    assert he._soak_calls["calls"] == 30
    assert he._soak_by_hook == {}
    assert _post(lane.port, _envelope("evolution-record", lane.target))[0] == 200            # the control: a served id is keyed
    assert set(he._soak_by_hook) <= {hook for hook, _event in he.HOOKS} and he._soak_by_hook == {"evolution-record": 1}


# --- 5. a fault in the sampler ------------------------------------------------------------------------------

def test_a_raising_row_builder_reaches_nobody(soak, monkeypatch):
    he.enable_soak(soak.dir)
    real = he._soak_row
    monkeypatch.setattr(he, "_soak_row", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    soak.clock["t"] += he.SOAK_EVERY_S
    he.soak_sample()                                                 # must not raise
    assert len(_rows(soak)) == 1                                     # still only the baseline
    monkeypatch.setattr(he, "_soak_row", real)
    soak.clock["t"] += he.SOAK_EVERY_S
    he.soak_sample()
    assert len(_rows(soak)) == 2                                     # the control: the next interval writes


def test_an_unwritable_directory_costs_a_row_and_never_a_hook(soak, lane, monkeypatch):
    he.enable_soak(soak.dir)
    blocker = soak.dir / "a-file"
    blocker.write_text("x", encoding="ascii")
    monkeypatch.setattr(he, "_soak_dir", blocker)                    # open() under a regular file raises NotADirectoryError
    soak.clock["t"] += he.SOAK_EVERY_S
    he.soak_sample()                                                 # must not raise
    assert _post(lane.port, _envelope("evolution-record", lane.target))[0] == 200
    monkeypatch.setattr(he, "_soak_dir", soak.dir)                   # the control: aimed at a directory it writes
    soak.clock["t"] += he.SOAK_EVERY_S
    he.soak_sample()
    assert len(_rows(soak)) == 2                                     # the baseline, and the row after the lost one


def test_enabling_into_an_unwritable_directory_does_not_raise(soak, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="ascii")
    he.enable_soak(blocker)                                          # the caller is the daemon's startup: it must come back
    assert not soak.file.exists()
    he.enable_soak(soak.dir)                                         # the control: a directory it can write gets the baseline
    assert len(_rows(soak)) == 1


# --- the wiring ---------------------------------------------------------------------------------------------

def _calls_named(tree: ast.AST, name: str) -> list:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and (getattr(n.func, "attr", None) == name or getattr(n.func, "id", None) == name)]


def _inside(tree: ast.AST, node: ast.AST, kind: type) -> list:
    return [outer for outer in ast.walk(tree) if isinstance(outer, kind)
            and any(inner is node for inner in ast.walk(outer))]


def test_main_wires_the_sampler_fail_open():
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    enable = _calls_named(tree, "enable_soak")
    assert len(enable) == 1, "the daemon's __main__ is the only caller of enable_soak"
    guards = [t for t in _inside(tree, enable[0], ast.Try)
              if any(isinstance(h.type, ast.Name) and h.type.id == "Exception" for h in t.handlers)]
    assert guards, "enable_soak must sit inside try/except Exception: a sampler that cannot start never stops the daemon"
    # the loop's callable is the one that guard hands over: soak_sample = hooks_eval.soak_sample, assigned next to enable_soak
    handed = [a for a in ast.walk(guards[0]) if isinstance(a, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == "soak_sample" for t in a.targets)
              and getattr(a.value, "attr", None) == "soak_sample"]
    assert len(handed) == 1, "the guard must assign soak_sample = hooks_eval.soak_sample, or the loop below samples nothing"
    # the loop that takes the sample is the supervisory loop: the one that also touches the host marker
    marker = _calls_named(tree, "touch_host_marker")
    assert len(marker) == 1
    loops = _inside(tree, marker[0], ast.While)
    assert loops, "control: the walker must find the supervisory loop through a call it is known to hold"
    sample = _calls_named(loops[0], "soak_sample")
    assert len(sample) == 1, "the supervisory loop calls soak_sample() once per tick"
    assert _calls_named(tree, "_start_owncloud_sync_thread"), "control: the walker finds a known call at the same level"


def test_nothing_else_in_the_tree_enables_the_sampler():
    callers = []
    for path in (Path(__file__).resolve().parents[1] / "src").rglob("*.py"):
        if path.name == "hooks_eval.py":
            continue
        if _calls_named(ast.parse(path.read_text(encoding="utf-8")), "enable_soak"):
            callers.append(path.name)
    assert callers == ["__main__.py"]
