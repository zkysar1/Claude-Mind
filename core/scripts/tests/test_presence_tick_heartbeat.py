"""presence-tick.py ticks a WORKER Body's liveness after EVERY tool call — .

bash-agent-inject.py ticks a Body's carrier only before Bash calls (g-115-8200).
A slow worker Body can spend hours in Read/Edit/Grep with no Bash call, its
carrier ages past the sweep's window, and the stranded-claim sweep releases its
live claim mid-work (zc-05, 2026-09-29 04:42). The PostToolUse '*' hook now makes
the same decision through _shared_tick.maybe_tick, on the same per-SID stamp, so
the two hooks together tick a Body at most once per interval.

WHAT THESE TESTS PIN (through presence-tick main(), spawn captured):
  1. a Read/Edit/Grep stretch ticks a worker Body `--body-only` once per
     interval, tagged via=post-tool, and ticks again once the interval passes.
  2. the Bash hook and this hook share ONE window, in both orders.
  3. the reducer (SID == running-session-id) is never ticked from here: this
     process runs with STORAGE_BACKEND=local, which the full tick was not built
     for, and the reducer keeps its diary and Bash cadences.
  4. a session with no carrier never ticks.
  5. under pytest WITHOUT the opt-in the spawn is refused (g-115-5310).
  6. a failing tick never costs the presence record.
  7. a PreToolUse call ticks at the START of any tool, tagged via=pre-tool, and
     writes no presence record; the same call's end shares that window.
  8. the registry runs this hook on PostToolUse for every tool and on PreToolUse for every tool
     except Bash (whose start is the Bash hook's) and the tools that end within seconds (their
     own PostToolUse tick lands inside the call's wall), so neither spawns a hook for nothing.
     A tool that can run long, a lookalike name and a name nobody has met still tick at their start.
  9. through the hooks the registry selects, a Read/Edit/Skill stretch still ticks a worker Body
     once per interval, at each call's end, and a long call still ticks at its start (g-115-13874).
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import time
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import hook_registry  # noqa: E402


def _paths():
    """The _paths module main() will import NOW. Other tests in the same process
    reload it, so an object captured at import time can be stale, and patching it
    leaves main() on the LIVE paths: the first scoped run did exactly that and
    wrote 9 records into the box's real presence log."""
    return importlib.import_module("_paths")


def _tick():
    """The _shared_tick module both hooks will import NOW (same reason as _paths)."""
    return importlib.import_module("_shared_tick")


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pt = _load("presence_tick_hb", "presence-tick.py")
bai = _load("bash_agent_inject_hb", "bash-agent-inject.py")

AGENT = "alpha"
WORKER = "sid-post-tool-worker-0001"
REDUCER = "sid-post-tool-reducer-0002"


def _root(tmp_path: Path, monkeypatch, *, carrier: bool = True, running: str = REDUCER) -> Path:
    """A staged project root with WORKER bound to AGENT, and _paths pointed at it."""
    root = tmp_path / "repo"
    adir = root / "agents" / AGENT
    sess = adir / "session"
    sess.mkdir(parents=True)
    (adir / "sessions" / WORKER).mkdir(parents=True)
    (adir / "sessions" / WORKER / "binding.yaml").write_text(f"agent: {AGENT}\n", encoding="utf-8")
    if carrier:
        (sess / f"body-heartbeat-{WORKER}.json").write_text(json.dumps({"sid": WORKER}), encoding="utf-8")
    (sess / "running-session-id").write_text(running, encoding="utf-8")
    (root / "world").mkdir()
    paths = _paths()
    monkeypatch.setattr(paths, "PROJECT_ROOT", root)
    monkeypatch.setattr(paths, "WORLD_DIR", root / "world")
    monkeypatch.setattr(paths, "AGENT_DIR", adir)
    # The agent must come from the staged binding, never from the env fallback
    # that conftest populates with a live agent name.
    monkeypatch.delenv("MIND_AGENT", raising=False)
    return root


def _capture(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(_tick(), "spawn_detached", lambda *a, **k: calls.append((a, k)))
    # The sanctioned opt-in: the spawn is captured, nothing reaches a daemon.
    monkeypatch.setenv("MIND_DIARY_SHARED_TICK_TEST", "1")
    return calls


def _post_tool(monkeypatch, tool: str, sid: str = WORKER) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool_name": tool, "session_id": sid})))
    return pt.main()


def _pre_tool(monkeypatch, tool: str, sid: str = WORKER) -> int:
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": sid}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    return pt.main()


def _stamp(root: Path, sid: str = WORKER) -> Path:
    return root / "core" / "logs" / "heartbeat-hook" / sid


def _backdate(p: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(p, (t, t))


def _presence_records(root: Path) -> int:
    p = root / "world" / "presence" / f"{AGENT}.jsonl"
    return len(p.read_text(encoding="utf-8").splitlines()) if p.exists() else 0


def test_a_read_edit_grep_stretch_ticks_a_worker_body_once_per_interval(tmp_path, monkeypatch):
    calls = _capture(monkeypatch)
    root = _root(tmp_path, monkeypatch)
    for tool in ("Read", "Edit", "Grep"):
        assert _post_tool(monkeypatch, tool) == 0
    assert len(calls) == 1, f"a no-Bash stretch must tick once per interval, got {calls!r}"
    args, kwargs = calls[0]
    assert args[1] == AGENT and args[2] == WORKER
    assert kwargs["body_only"] is True and kwargs["via"] == "post-tool"
    assert _stamp(root).exists(), "the per-SID stamp the Bash hook also reads was not written"
    _backdate(_stamp(root), _tick().SHARED_HEARTBEAT_INTERVAL_S + 5)
    assert _post_tool(monkeypatch, "Edit") == 0
    assert len(calls) == 2, "once the interval has passed, the next Edit must tick again"
    assert _presence_records(root) == 4, "the presence record must still be written on every call"


def test_the_bash_hook_and_the_post_tool_hook_share_one_window(tmp_path, monkeypatch):
    calls = _capture(monkeypatch)
    root = _root(tmp_path, monkeypatch)
    bai._maybe_tick_heartbeat(AGENT, WORKER, root)
    assert len(calls) == 1 and calls[0][1]["body_only"] is True
    _post_tool(monkeypatch, "Read")
    assert len(calls) == 1, "a Bash-hook tick must hold off the post-tool tick for the interval"
    _backdate(_stamp(root), _tick().SHARED_HEARTBEAT_INTERVAL_S + 5)
    _post_tool(monkeypatch, "Read")
    assert len(calls) == 2
    bai._maybe_tick_heartbeat(AGENT, WORKER, root)
    assert len(calls) == 2, "a post-tool tick must hold off the Bash-hook tick for the interval"


def test_the_reducer_is_left_to_its_own_cadences(tmp_path, monkeypatch):
    calls = _capture(monkeypatch)
    root = _root(tmp_path, monkeypatch, running=WORKER)
    _post_tool(monkeypatch, "Read")
    assert calls == [], "the post-tool hook must never run the reducer's full tick"
    assert not (root / "agents" / AGENT / "session" / "claim-renewal-last").exists()


def test_a_session_without_a_carrier_never_ticks(tmp_path, monkeypatch):
    calls = _capture(monkeypatch)
    root = _root(tmp_path, monkeypatch, carrier=False)
    _post_tool(monkeypatch, "Read")
    assert calls == []
    assert not (root / "agents" / AGENT / "session" / f"body-heartbeat-{WORKER}.json").exists(), (
        "the hook must never CREATE a carrier: /start and the tick own that")
    assert _presence_records(root) == 1


def test_pytest_without_opt_in_refuses_the_spawn(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(_tick(), "spawn_detached", lambda *a, **k: calls.append((a, k)))
    monkeypatch.delenv("MIND_DIARY_SHARED_TICK_TEST", raising=False)
    _root(tmp_path, monkeypatch)
    _post_tool(monkeypatch, "Read")
    assert calls == [], "under pytest without the opt-in the tick must be refused (g-115-5310)"


def test_a_failing_tick_never_costs_the_presence_record(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("tick failed")

    monkeypatch.setattr(_tick(), "maybe_tick", boom)
    root = _root(tmp_path, monkeypatch)
    assert _post_tool(monkeypatch, "Edit") == 0
    assert _presence_records(root) == 1


def test_a_long_non_bash_call_is_ticked_at_its_start(tmp_path, monkeypatch):
    """zc-02, 2026-09-30: a 10-minute model call chose deep_think, which ran about
    28.5 min. The Bash hook ticks before Bash only and this hook ran only after a
    call, so nothing ticked at deep_think's start and the carrier aged 38.6 min while
    the Body worked. On PreToolUse the hook ticks and writes no presence record:
    presence still records each call once, when it ends."""
    calls = _capture(monkeypatch)
    root = _root(tmp_path, monkeypatch)
    assert _pre_tool(monkeypatch, "deep_think") == 0
    assert len(calls) == 1, f"a call's start must tick once the interval allows, got {calls!r}"
    assert calls[0][1]["body_only"] is True and calls[0][1]["via"] == "pre-tool"
    assert _presence_records(root) == 0, "a PreToolUse call must not write a presence record"
    assert _post_tool(monkeypatch, "deep_think") == 0
    assert len(calls) == 1, "the call's own end must share the window its start opened"
    assert _presence_records(root) == 1


def test_a_bash_start_is_left_to_the_bash_hook(tmp_path, monkeypatch):
    """bash-agent-inject ticks before Bash. Two emitters on one event could race
    through the carrier's shared .tmp on a host that runs hooks in parallel."""
    calls = _capture(monkeypatch)
    root = _root(tmp_path, monkeypatch)
    assert _pre_tool(monkeypatch, "Bash") == 0
    assert calls == [] and not _stamp(root).exists()
    assert _pre_tool(monkeypatch, "Read") == 0
    assert len(calls) == 1 and calls[0][1]["via"] == "pre-tool"


# The tools whose call is over within seconds. A Pre tick adds coverage of a call that is still running; for these the call's own
# Post tick lands inside the call's wall, so the registry does not spawn the hook for them at PreToolUse. Measured over this
# box's Claude Code transcripts (62 files, 4.9 GB;  U7): 38,668 calls of Read, Edit, Write, Skill, ScheduleWakeup and
# ToolSearch, the longest 131.5 s, none past the 600 s tick interval. A tool not named stays in the Pre block, so an unknown long
# tool still ticks at its start.
INSTANT = ("Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "Glob", "Grep", "LS", "TodoWrite", "TodoRead", "ToolSearch",
           "Skill", "ScheduleWakeup")
# Tools that can run for minutes with no other hook firing, and names that only LOOK like an instant tool (an exclusion that
# matched a prefix or a suffix would sweep them out).
RUNS_LONG = ("Task", "Agent", "WebFetch", "WebSearch", "Monitor", "TaskStop", "TaskOutput", "BashOutput", "KillShell",
             "AskUserQuestion", "mcp__srv__tool", "deep_think")
LOOKALIKES = ("Reader", "ReadFile", "Editor", "Writer", "Skills", "Globs", "Grepper", "LSX", "MultiEditor", "ToolSearchX",
              "ScheduleWakeups", "mcp__srv__Read", "mcp__srv__Skill", "Bash2", "bashx")


def _settings():
    return hook_registry.effective_settings(json.loads(
        (CORE_SCRIPTS.parents[1] / ".claude" / "settings.json").read_text(encoding="utf-8")))


def _runs(settings, command: str, event: str, tool: str, aliases: bool) -> bool:
    return any(command in h["command"]
               for h in hook_registry.select_children(settings, event, tool, aliases=aliases))


def test_settings_run_the_hook_before_every_tool_that_can_run_long_and_after_every_tool():
    """The PreToolUse half is wiring: a lost entry would silently undo it. A Bash start is the
    Bash hook's (the test above), so the registry leaves Bash out of the Pre block: for a Bash call
    the hook is a process tree started only to return at once, under the only 5 s budget of the
    PreToolUse hooks (g-115-13874). It leaves out the instant tools for the same reason: a Pre tick
    only adds coverage of a call still running, and an instant call is over before its own Post tick
    matters (the next test ticks through the selected hooks). The exclusion can fail in BOTH
    directions (guard-1901): a name that should be out and is in costs a spawn on every call, and a
    name that should be in and is out loses the tick of a long call. Each direction is asserted."""
    settings = _settings()
    for aliases in (False, True):  # Claude Code tests the wire name; the Zak-Code harness also its aliases
        for tool in RUNS_LONG + LOOKALIKES:
            assert _runs(settings, "core/scripts/presence-tick.sh", "PreToolUse", tool, aliases), \
                f"presence-tick.sh must run on PreToolUse for {tool} (aliases={aliases}): a call that can run long is ticked at its start"
        for tool in ("Bash",) + INSTANT:
            assert not _runs(settings, "core/scripts/presence-tick.sh", "PreToolUse", tool, aliases), \
                f"do not spawn presence-tick.sh at PreToolUse for {tool} (aliases={aliases}): a Bash start is the Bash hook's, an instant call has its Post tick"
        for tool in ("Bash",) + INSTANT + RUNS_LONG + LOOKALIKES:
            assert _runs(settings, "core/scripts/presence-tick.sh", "PostToolUse", tool, aliases), \
                f"presence-tick.sh must run on PostToolUse for {tool} (aliases={aliases})"
        assert _runs(settings, "core/scripts/bash-agent-inject.sh", "PreToolUse", "Bash", aliases), \
            "the premise of leaving Bash out: bash-agent-inject.sh must tick a Bash start"


def _call(monkeypatch, settings, tool: str, sid: str = WORKER) -> list:
    """One tool call as the harness makes it: the registry picks the hooks of each event, and only a hook it picks runs.
    Returns the events presence-tick ran for."""
    ran = []
    for event in ("PreToolUse", "PostToolUse"):
        if _runs(settings, "core/scripts/presence-tick.sh", event, tool, False):
            payload = {"hook_event_name": event, "tool_name": tool, "session_id": sid}
            monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
            assert pt.main() == 0
            ran.append(event)
    return ran


def test_a_stretch_without_bash_still_ticks_a_worker_body_through_the_registry_wiring(tmp_path, monkeypatch):
    """ kept after the instant tools left the Pre block ( U7). The carrier is ticked by the hooks the registry
    really selects, not by a main() the test calls by hand: an instant call is ticked at its end, once per interval, and a call
    that can run long is ticked at its start, its end sharing that window."""
    settings = _settings()
    calls = _capture(monkeypatch)
    root = _root(tmp_path, monkeypatch)
    for tool in ("Read", "Edit", "Skill", "ScheduleWakeup", "Grep", "Write", "ToolSearch"):
        assert _call(monkeypatch, settings, tool) == ["PostToolUse"], f"{tool}: the registry must run the hook at its end only"
    assert len(calls) == 1, f"a stretch of instant calls must tick once per interval, got {calls!r}"
    assert calls[0][1]["body_only"] is True and calls[0][1]["via"] == "post-tool"
    _backdate(_stamp(root), _tick().SHARED_HEARTBEAT_INTERVAL_S + 5)
    assert _call(monkeypatch, settings, "Read") == ["PostToolUse"]
    assert len(calls) == 2 and calls[1][1]["via"] == "post-tool", "once the interval has passed, the next instant call ticks at its end"
    assert _presence_records(root) == 8, "the presence record is still written once per call, at its end"
    _backdate(_stamp(root), _tick().SHARED_HEARTBEAT_INTERVAL_S + 5)
    assert _call(monkeypatch, settings, "WebFetch") == ["PreToolUse", "PostToolUse"]
    assert len(calls) == 3 and calls[2][1]["via"] == "pre-tool", "a call that can run long must be ticked when it starts"
    assert _presence_records(root) == 9
