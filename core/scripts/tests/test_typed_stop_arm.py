"""test_typed_stop_arm.py — a typed /stop arms the stop signal by itself ().

Zak-Code runs core/scripts/typed-stop-arm.sh from its OnSkillSelected hook, declared in the tracked
.zakcode/settings.json (a file Claude Code never reads), with the lifecycle payload on stdin and before the
skill's page is delivered. `data.source` says who selected the skill: "command" is a person's typed line,
"tool" is the model's own use_skill, "harness" is the loop. A served run's ending is a typed `/stop <agent>`,
and the /stop skill's first act, arming stop-requested, used to be an instruction the model had to elect to
follow. The hook does that act: stop-target-mode first, then the signal, with the mode removed again when the
signal cannot be set.

Two layers. typed_stop_arm.decide is pure, so one assertion per branch and the order of the refusals. The
wrapper is driven as a subprocess under a throwaway agent beneath the real PROJECT_ROOT, torn down in finally
(the pattern of test_observation_received_hook.py), with MIND_AGENT, MIND_AGENT and MIND_SID scrubbed so the
launching shell never chooses the agent (guard-1515: the environment is an input). Pure file routing: no daemon,
no world store.

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_typed_stop_arm.py -q
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
HOOK = CORE_SCRIPTS / "typed-stop-arm.sh"
SETTINGS = PROJECT_ROOT / ".zakcode" / "settings.json"
CATALOG = PROJECT_ROOT / "core" / "config" / "conventions" / "stop-signal-writers.md"
RULE = PROJECT_ROOT / ".claude" / "rules" / "stop-hook-compliance.md"

for _p in (TESTS_DIR, CORE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import typed_stop_arm as tsa  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

# Per process, so parallel workers (pytest-xdist) never share, or tear down, one agent dir.
THROWAWAY = f"_tsa_test_agent_{os.getpid()}_"
RUNNER = "c3c3c3c3-0000-4000-8000-0000000000c3"
OBSERVER = "b2b2b2b2-0000-4000-8000-0000000000b2"
WORKER = "a1a1a1a1-0000-4000-8000-0000000000a1"
UNBOUND = "e5e5e5e5-0000-4000-8000-0000000000e5"


# ---------------------------------------------------------------- the decision, one assertion per branch

GOOD = dict(skill="stop", source="command", agent="a", addressed_to="a", session_id="s", state="RUNNING",
            runner_sid="s", is_worker=False, stop_requested=False, stop_loop=False)


def _decide(**over):
    return tsa.decide(**{**GOOD, **over})


def test_a_typed_stop_to_the_runner_of_a_running_agent_arms():
    assert _decide() == (tsa.ARM, "typed-stop")


def test_an_absent_runner_id_still_arms():
    # Only a DEFINITE mismatch is an observer; a runner file nobody has written yet is not one.
    assert _decide(runner_sid="") == (tsa.ARM, "typed-stop")


def test_the_match_ignores_case_and_padding():
    assert _decide(skill=" STOP ", source="Command") == (tsa.ARM, "typed-stop")


@pytest.mark.parametrize("skill,source", [
    ("stop", "tool"),            # the model chose it: it cannot arm a stop by choosing /stop
    ("stop", "harness"),         # the loop delivered it
    ("stop", ""), ("stop", None),
    ("aspirations", "command"),  # a typed line, but not a stop
    ("stop-now", "command"),     # a whole-word match, never a prefix
    ("", ""), (None, None),
])
def test_anything_but_a_typed_stop_is_silent(skill, source):
    assert _decide(skill=skill, source=source) == (tsa.SKIP, tsa.SILENT)


@pytest.mark.parametrize("line,agent", [
    ("/stop echo", "echo"),
    ("  /STOP  echo  ", "echo"),           # case of the command and padding do not matter; the name's case does
    ('"/stop echo"', "echo"),              # a loader that leaves the quotes on
    ("'/stop echo'", "echo"),
    ("/stop echo --reader", "echo"),       # extra tokens are the skill's business
    ("/stop echo --save", "echo"),         # the host's chat-run ending line ()
    ("/stop", ""), ("/stop ", ""),         # a bare stop addresses nobody
    ("", ""), (None, ""),
    ("stop echo", ""), ("/start echo", ""), ("echo", ""),
])
def test_the_ending_line_names_the_agent_it_is_addressed_to(line, agent):
    assert tsa.ending_agent(line) == agent


@pytest.mark.parametrize("over,reason", [
    (dict(agent=""), "no-agent"),
    (dict(addressed_to=""), "no-ending-line"),
    (dict(addressed_to="b"), "other-agent"),
    (dict(session_id=""), "no-session"),
    (dict(is_worker=True), "worker"),
    (dict(state="IDLE"), "not-running"),
    (dict(state=""), "not-running"),
    (dict(runner_sid="other"), "observer"),
    (dict(stop_loop=True), "stop-in-progress"),
    (dict(stop_requested=True), "already-armed"),
])
def test_each_refusal_names_its_reason(over, reason):
    assert _decide(**over) == (tsa.SKIP, reason)


def test_the_refusals_are_ordered_and_a_line_that_is_not_a_typed_stop_outranks_them_all():
    facts = dict(agent="", addressed_to="", session_id="", is_worker=True, state="IDLE", runner_sid="other",
                 stop_loop=True, stop_requested=True)
    assert _decide(**facts, skill="stop", source="tool") == (tsa.SKIP, tsa.SILENT)
    # Each fix reveals the next refusal, so the order is the contract: the address is checked before the
    # role, an unreadable role (no session) is refused before it can read as a reducer, and a stop
    # already in progress is refused last.
    steps = [
        ("no-agent", dict(agent="a")),
        ("no-ending-line", dict(addressed_to="b")),
        ("other-agent", dict(addressed_to="a")),
        ("no-session", dict(session_id="s")),
        ("worker", dict(is_worker=False)),
        ("not-running", dict(state="RUNNING")),
        ("observer", dict(runner_sid="s")),
        ("stop-in-progress", dict(stop_loop=False)),
        ("already-armed", dict(stop_requested=False)),
    ]
    for reason, fix in steps:
        assert _decide(**facts) == (tsa.SKIP, reason)
        facts.update(fix)
    assert _decide(**facts) == (tsa.ARM, "typed-stop")


# ---------------------------------------------------------------- the wrapper, against a throwaway agent

@contextmanager
def _agent(state="RUNNING", runner=RUNNER, sids=(RUNNER,), workers=()):
    """Throwaway agent: `sids` are bound to it, `workers` carry their own working-memory.yaml (the
    non-reducer Body marker), `runner` is running-session-id (None = no file). Yields its dir."""
    adir = PROJECT_ROOT / "agents" / THROWAWAY
    try:
        (adir / "session").mkdir(parents=True, exist_ok=True)
        # newline="" (guard-1688): _paths.sh sources this conf. The binding resolver refuses an agent dir
        # without one.
        (adir / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8", newline="")
        for sid in sids:
            sd = adir / "sessions" / sid
            sd.mkdir(parents=True, exist_ok=True)
            (sd / "binding.yaml").write_text(
                f"session_id: {sid}\nagent: {THROWAWAY}\nmode: autonomous\n"
                "started_at: '2026-01-01T00:00:00'\nstarted_by: test\n",
                encoding="utf-8", newline="")
        for sid in workers:
            (adir / "sessions" / sid / "working-memory.yaml").write_text("{}\n", encoding="utf-8", newline="")
        if state is not None:
            (adir / "session" / "agent-state").write_text(state + "\n", encoding="utf-8")
        if runner is not None:
            (adir / "session" / "running-session-id").write_text(runner + "\n", encoding="utf-8")
        yield adir
    finally:
        if adir.name == THROWAWAY and adir.is_dir():
            shutil.rmtree(adir, ignore_errors=True)


def _signal(adir: Path) -> Path:
    return adir / "session" / "stop-requested"


def _mode(adir: Path) -> Path:
    return adir / "session" / "stop-target-mode"


def _log(adir: Path) -> str:
    p = adir / "session" / "typed-stop-arm.log"
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def _payload(skill="stop", source="command", sid=RUNNER, top=None) -> str:
    """The lifecycle payload Zak-Code writes to the hook's stdin for a selected skill. `top` adds keys
    beside `data`, at the payload's top level."""
    data = {"skill": skill, "query": f"/{skill} {THROWAWAY}"}
    if source is not None:
        data["source"] = source
    return json.dumps({"hook_event_name": "OnSkillSelected", "session_id": sid,
                       "cwd": str(PROJECT_ROOT), "data": data, **(top or {})})


_STANDARD_ENDING = object()


def _run(stdin: str, *, agent_env: str | None = None, hook: Path = HOOK, extra_env=None,
         ending=_STANDARD_ENDING):
    """Run the hook the way the runtime does: payload on stdin, cwd = workspace root. `ending` is the
    served process's ZAKCODE_RUN_STOP_MESSAGE: by default the line the vessel provisioning writes for
    the throwaway agent, None = not set."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_AGENT", "MIND_AGENT", "MIND_SID", "MIND_AGENT_DIR", tsa.ENDING_LINE_ENV)}
    env["STORAGE_BACKEND"] = "local"   # guard-955
    if agent_env is not None:
        env["MIND_AGENT"] = agent_env
    if ending is _STANDARD_ENDING:
        ending = f"/stop {THROWAWAY}"
    if ending is not None:
        env[tsa.ENDING_LINE_ENV] = ending
    env.update(extra_env or {})
    return subprocess.run([BASH, str(hook)], input=stdin, text=True, capture_output=True,
                          env=env, cwd=str(PROJECT_ROOT), timeout=60)


def _line(adir: Path, what: str, why: str, sid: str = RUNNER) -> bool:
    pattern = (r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d typed-stop-arm %s reason=%s agent=%s sid=%s\n"
               % (re.escape(what), re.escape(why), re.escape(THROWAWAY), re.escape(sid)))
    return re.fullmatch(pattern, _log(adir)) is not None


def test_a_typed_stop_to_the_runner_arms_the_signal_with_the_mode_beside_it():
    # The vessel's shape: nothing in the environment names the agent, the session's binding does.
    with _agent() as adir:
        proc = _run(_payload())
        assert proc.returncode == 0, proc.stderr
        assert _signal(adir).is_file()
        assert _signal(adir).read_text(encoding="utf-8") == ""   # the framework's writers leave it empty
        assert _mode(adir).read_text(encoding="utf-8") == "assistant"
        assert _line(adir, "armed", "typed-stop"), _log(adir)


def test_the_environment_can_name_the_agent_too():
    with _agent() as adir:
        assert _run(_payload(), agent_env=THROWAWAY).returncode == 0
        assert _signal(adir).is_file()


def test_a_workspace_that_declares_no_ending_line_is_untouched():
    # An interactive session, or a vessel the platform does not end through the say slot. The typed line
    # may be a bare /stop (the skill refuses it) or name another agent, and its arguments are not in the
    # payload, so nothing here can say it is the one this agent was addressed by.
    with _agent() as adir:
        assert _run(_payload(), ending=None).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _line(adir, "skipped", "no-ending-line")


@pytest.mark.parametrize("ending,reason", [
    ("/stop someone-else", "other-agent"),
    ("/stop", "no-ending-line"),
    ("/start " + THROWAWAY, "no-ending-line"),
    ("", "no-ending-line"),
])
def test_an_ending_line_that_does_not_name_this_agent_does_not_arm_it(ending, reason):
    with _agent() as adir:
        assert _run(_payload(), ending=ending).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _line(adir, "skipped", reason)


def test_the_ending_line_may_arrive_quoted_and_with_a_flag():
    # The mode is still the default: the hook reads the line for its address, never for its flags.
    with _agent() as adir:
        assert _run(_payload(), ending=f'"/stop {THROWAWAY} --reader"').returncode == 0
        assert _signal(adir).is_file()
        assert _mode(adir).read_text(encoding="utf-8") == "assistant"


def test_the_decision_reads_the_payloads_data_not_its_top_level():
    # A top-level "source" is not the selection's: only data.source says who chose the skill.
    with _agent() as adir:
        assert _run(_payload(source="tool", top={"source": "command"})).returncode == 0
        assert not _signal(adir).exists()
        assert _log(adir) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges on Windows")
def test_the_mode_exists_when_the_signal_is_set(tmp_path):
    # graceful-stop D7 reads stop-target-mode with no fallback, so it must be on disk BEFORE stop-requested.
    # A copy of the hook beside a session-signal-set.sh shim that records the mode file at the instant it
    # is called, then does the real write. The other helpers are the real ones, by symlink: the decision
    # module resolves its own symlinks, so it still finds this checkout's PROJECT_ROOT.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("typed-stop-arm.sh", "_python_launcher.sh", "typed_stop_arm.py", "session-signal-exists.sh"):
        (scripts / name).symlink_to(CORE_SCRIPTS / name)
    (scripts / "session-signal-set.sh").write_text(
        '#!/usr/bin/env bash\n'
        'if [ -f "$TSA_PROBE_DIR/stop-target-mode" ]; then printf present > "$TSA_PROBE_OUT"; '
        'else printf absent > "$TSA_PROBE_OUT"; fi\n'
        'exec bash "$TSA_REAL_SCRIPTS/session-signal-set.sh" "$@"\n', encoding="utf-8", newline="")
    probe = tmp_path / "probe"
    with _agent() as adir:
        proc = _run(_payload(), hook=scripts / "typed-stop-arm.sh", extra_env={
            "TSA_PROBE_DIR": str(adir / "session"), "TSA_PROBE_OUT": str(probe),
            "TSA_REAL_SCRIPTS": str(CORE_SCRIPTS)})
        assert proc.returncode == 0, proc.stderr
        assert probe.read_text(encoding="utf-8") == "present"
        assert _signal(adir).is_file()


@pytest.mark.parametrize("skill,source", [
    ("stop", "tool"), ("stop", "harness"), ("stop", None), ("aspirations", "command"), ("prime", "command"),
])
def test_anything_but_a_typed_stop_writes_nothing_and_logs_nothing(skill, source):
    with _agent() as adir:
        proc = _run(_payload(skill, source))
        assert proc.returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _log(adir) == ""   # the silent verdict: every skill selection runs this hook


@pytest.mark.parametrize("stdin", ["not json {", "", "[]", '{"data": "stop"}', "null"])
def test_an_unreadable_payload_arms_nothing_even_with_the_agent_named(stdin):
    with _agent() as adir:
        assert _run(stdin, agent_env=THROWAWAY).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _log(adir) == ""


@pytest.mark.parametrize("sid", [UNBOUND, "bad sid with spaces"])
def test_no_agent_bound_to_the_session_arms_nothing(sid):
    # NO_AGENT: this session never ran /start. The throwaway agent is RUNNING and its runner is another
    # session, and it must be untouched by a typed stop that belongs to none of its sessions.
    with _agent() as adir:
        assert _run(_payload(sid=sid)).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _log(adir) == ""


def test_no_session_id_is_refused_and_logged_even_when_the_environment_names_the_agent():
    # The role cannot be told (a worker would raise the agent-wide signal a reducer on another machine reads),
    # so the answer is refusal, never the reducer branch's write (guard-6178).
    with _agent() as adir:
        assert _run(_payload(sid=""), agent_env=THROWAWAY).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _line(adir, "skipped", "no-session", sid="")


def test_a_worker_body_never_arms_the_agent_wide_signal():
    with _agent(sids=(RUNNER, WORKER), workers=(WORKER,)) as adir:
        assert _run(_payload(sid=WORKER)).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _line(adir, "skipped", "worker", sid=WORKER)


def test_an_observer_session_never_arms_the_runners_signal():
    with _agent(sids=(RUNNER, OBSERVER)) as adir:
        assert _run(_payload(sid=OBSERVER)).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _line(adir, "skipped", "observer", sid=OBSERVER)


def test_an_idle_agent_is_left_alone():
    with _agent(state="IDLE", runner=None) as adir:
        assert _run(_payload()).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _line(adir, "skipped", "not-running")


def test_a_stop_already_completing_is_left_alone():
    with _agent() as adir:
        (adir / "session" / "stop-loop").touch()
        assert _run(_payload()).returncode == 0
        assert not _signal(adir).exists() and not _mode(adir).exists()
        assert _line(adir, "skipped", "stop-in-progress")


def test_a_signal_already_armed_keeps_the_mode_the_skill_wrote():
    # The /stop skill rewrites the mode in its Step 1 (a `--reader` flag), then finds the signal present
    # and chains the loop without setting it again. A second typed /stop must not undo that mode.
    with _agent() as adir:
        assert _run(_payload()).returncode == 0
        _mode(adir).write_text("reader", encoding="utf-8")
        assert _run(_payload()).returncode == 0
        assert _mode(adir).read_text(encoding="utf-8") == "reader"
        assert _signal(adir).is_file()
        log = _log(adir).splitlines()
        assert len(log) == 2 and " armed " in log[0] and " skipped reason=already-armed " in log[1]


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges on Windows")
def test_a_signal_that_cannot_be_set_takes_the_mode_back_and_the_hook_still_exits_zero(tmp_path):
    # A stop-requested path the setter cannot create: a dangling symlink into a missing dir (as in
    # test_observation_received_hook). A mode left behind with no signal would be read by nothing, and
    # would survive into the next stop as a stale target.
    with _agent() as adir:
        _signal(adir).symlink_to(tmp_path / "missing-dir" / "stop-requested")
        proc = _run(_payload())
        assert proc.returncode == 0
        assert not _signal(adir).exists()          # still dangling: nothing was written
        assert not _mode(adir).exists()            # the mode written first is removed again
        assert _line(adir, "failed", "stop-requested-not-set-mode-reverted")


def test_a_mode_that_cannot_be_written_sets_no_signal():
    # The signal is never raised without the mode beside it: D7 would crash reading it.
    with _agent() as adir:
        _mode(adir).mkdir()   # a directory where the file goes
        proc = _run(_payload())
        assert proc.returncode == 0
        assert not _signal(adir).exists()
        assert _line(adir, "failed", "stop-target-mode-not-written")


# ---------------------------------------------------------------- declaration and catalog

def test_the_tracked_settings_declare_this_hook():
    # The runtime reads .zakcode/settings.json and ignores a matcher on this event, so the hook runs for
    # every skill selection and the decision, not the declaration, narrows it to a typed /stop.
    hooks = json.loads(SETTINGS.read_text(encoding="utf-8"))["hooks"]
    entries = hooks["OnSkillSelected"]
    commands = [h for e in entries for h in e["hooks"]]
    assert [h["command"] for h in commands] == ['bash "$CLAUDE_PROJECT_DIR"/core/scripts/typed-stop-arm.sh']
    assert all(h["type"] == "command" and isinstance(h["timeout"], int) and h["timeout"] > 0 for h in commands)
    assert HOOK.is_file()


def _stop_requested_section() -> tuple[str, str]:
    text = CATALOG.read_text(encoding="utf-8")
    start = text.index("## `stop-requested` writers (")
    end = text.index("\n## ", start + 1)
    section = text[start:end]
    return section.splitlines()[0], section


def test_the_catalog_count_equals_the_writers_it_lists():
    # The catalog asks whoever adds a writer to update its count in the same change.
    heading, section = _stop_requested_section()
    titles = re.findall(r"^### \d+\. (.+)$", section, flags=re.M)
    scripts = [t for t in titles if ".sh`" in t]
    declared = re.search(r"\((\d+) scripts \+ (\d+) out-of-repo", heading)
    assert declared, heading
    assert (int(declared.group(1)), int(declared.group(2))) == (len(scripts), len(titles) - len(scripts)), heading
    assert any("typed-stop-arm.sh" in t for t in titles)


def test_the_rule_names_the_writer_beside_the_others():
    text = RULE.read_text(encoding="utf-8")
    assert "typed-stop-arm.sh" in text and "loop-exhaustion-fence.sh" in text
