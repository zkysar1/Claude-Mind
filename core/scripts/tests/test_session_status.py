"""session-status.sh: state, mode, persona and loop-active in one read-only call.

/respond Steps 1-2 and Tiers 1/3 made three or four reader calls; the script runs
the same four canonical readers and prints the State Reporting line of
.claude/rules/user-interaction.md. Unit tests inject the reader runner; the last
group runs the real wrapper and readers in a tmp project root and checks that
nothing under the agent dir changed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
REPO = CORE_SCRIPTS.parents[1]
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

AGENT = "statusagent"


def _load():
    spec = importlib.util.spec_from_file_location(
        "session_status", CORE_SCRIPTS / "session-status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


ss = _load()


def _runner(state=(0, "IDLE\n", ""), mode=(0, "assistant\n", ""),
            persona=(0, "true\n", ""), loop=(1, "", ""), calls=None):
    table = {ss.STATE_READER: state, ss.MODE_READER: mode,
             ss.PERSONA_READER: persona, ss.LOOP_READER: loop}

    def run(script, *args):
        if calls is not None:
            calls.append((script, *args))
        return table[script]
    return run


def _main(capsys, *argv, **readers):
    rc = ss.main(list(argv), runner=_runner(**readers))
    out, err = capsys.readouterr()
    return rc, out.strip(), err


# ───────────────────────────── injected readers ─────────────────────────────

def test_prints_the_state_reporting_line(capsys):
    rc, out, err = _main(capsys)
    assert (rc, out, err) == (
        0, "State: IDLE | Mode: assistant | Persona: ON | Loop: INACTIVE", "")


def test_json_carries_the_same_four_fields(capsys):
    rc, out, _ = _main(capsys, "--json", state=(0, "RUNNING\n", ""),
                       mode=(0, "autonomous\n", ""), persona=(0, "false\n", ""),
                       loop=(0, "", ""))
    assert rc == 0
    assert json.loads(out) == {"state": "RUNNING", "mode": "autonomous",
                               "persona": "OFF", "loop": "ACTIVE"}


def test_calls_each_canonical_reader_once():
    calls = []
    ss.read_status(_runner(calls=calls))
    assert calls == [(ss.STATE_READER,), (ss.MODE_READER,), (ss.PERSONA_READER,),
                     (ss.LOOP_READER, "loop-active")]
    assert ss.STATE_READER == "session-state-get.sh"
    assert ss.MODE_READER == "session-mode-get.sh"
    assert ss.PERSONA_READER == "session-persona-get.sh"
    assert ss.LOOP_READER == "session-signal-exists.sh"


@pytest.mark.parametrize("raw,shown", [
    ("true", "ON"), ("false", "OFF"), ("unset", "unset"), ("no_agent", "no_agent")])
def test_persona_maps_true_false_and_passes_the_rest_through(raw, shown):
    status, errors = ss.read_status(_runner(persona=(0, raw + "\n", "")))
    assert (status["persona"], errors) == (shown, [])


def test_reader_answers_pass_through_unchanged():
    """`reader` is the mode reader's own answer for an absent agent-mode file, and
    UNINITIALIZED the state reader's for an absent agent-state: neither is guessed."""
    status, errors = ss.read_status(_runner(state=(0, "UNINITIALIZED\n", ""),
                                            mode=(0, "reader\n", "")))
    assert errors == []
    assert (status["state"], status["mode"]) == ("UNINITIALIZED", "reader")


def test_no_agent_skips_the_signal_reader():
    calls = []
    status, errors = ss.read_status(_runner(
        state=(0, "NO_AGENT\n", ""), mode=(0, "NO_AGENT\n", ""),
        persona=(0, "no_agent\n", ""), calls=calls))
    assert errors == []
    assert status == {"state": "NO_AGENT", "mode": "NO_AGENT",
                      "persona": "no_agent", "loop": "NO_AGENT"}
    assert (ss.LOOP_READER, "loop-active") not in calls


@pytest.mark.parametrize("field,reader", [
    ("state", "state"), ("mode", "mode"), ("persona", "persona")])
def test_a_failed_reader_is_unknown_and_exits_1(capsys, field, reader):
    rc, out, err = _main(capsys, "--json", **{reader: (1, "", "boom\n")})
    status = json.loads(out)
    assert rc == 1
    assert status[field] == "unknown"
    assert all(v != "unknown" for k, v in status.items() if k != field)
    script = getattr(ss, reader.upper() + "_READER")
    assert f"{script} exited 1: boom" in err


@pytest.mark.parametrize("result", [(0, "", ""), (0, "IDLE\nRUNNING\n", "")])
def test_empty_or_multiline_output_is_unknown(capsys, result):
    rc, out, err = _main(capsys, state=result)
    assert rc == 1 and out.startswith("State: unknown |")
    assert ss.STATE_READER in err


@pytest.mark.parametrize("loop", [(2, "", "ERROR: Invalid signal name\n"),
                                  (1, "", "Error: no agent active\n"),
                                  (124, "", "timed out after 30s")])
def test_loop_reader_errors_are_unknown_not_inactive(capsys, loop):
    rc, out, err = _main(capsys, loop=loop)
    assert rc == 1 and out.endswith("Loop: unknown")
    assert "session-signal-exists.sh loop-active exited" in err


def test_run_reader_reports_timeout_and_launch_failure(monkeypatch):
    def timeout(*a, **k):
        raise subprocess.TimeoutExpired(cmd="x", timeout=ss.TIMEOUT)
    monkeypatch.setattr(ss.subprocess, "run", timeout)
    assert ss.run_reader(ss.STATE_READER)[0] == 124

    def missing(*a, **k):
        raise FileNotFoundError("no bash")
    monkeypatch.setattr(ss.subprocess, "run", missing)
    rc, out, err = ss.run_reader(ss.STATE_READER)
    assert (rc, out) == (127, "") and "no bash" in err


# ───────────────────────────── --persona ─────────────────────────────

PROFILE = """strategy:
  mode: "autonomous"
persona:
  tone: "direct"
  verbosity: "concise"
  personality_notes: ""
  use_knowledge_in_chat: true
  surface_pending_questions: false
"""
SETTINGS_LINE = ("Persona settings: tone=direct, verbosity=concise, personality_notes=\"\", "
                 "use_knowledge_in_chat=true, surface_pending_questions=false")


def _persona(capsys, tmp_path, *argv, profile=PROFILE, **readers):
    path = tmp_path / "profile.yaml"
    if profile is not None:
        path.write_text(profile, encoding="utf-8")
    rc = ss.main(["--persona", *argv], runner=_runner(**readers), profile_path=lambda: path)
    out, err = capsys.readouterr()
    return rc, out.strip(), err


def _no_profile():
    raise AssertionError("the profile was resolved without --persona")


@pytest.mark.parametrize("argv,expected", [
    ([], "State: IDLE | Mode: assistant | Persona: ON | Loop: INACTIVE"),
    (["--json"], '{"loop": "INACTIVE", "mode": "assistant", "persona": "ON", "state": "IDLE"}')])
def test_without_the_flag_output_and_reads_are_unchanged(capsys, argv, expected):
    """The pre-flag output, byte for byte, and the profile is never looked up."""
    calls = []
    rc = ss.main(argv, runner=_runner(calls=calls), profile_path=_no_profile)
    out, err = capsys.readouterr()
    assert (rc, out, err) == (0, expected + "\n", "")
    assert len(calls) == 4


def test_persona_prints_the_profile_settings_in_file_order(capsys, tmp_path):
    rc, out, err = _persona(capsys, tmp_path)
    assert (rc, err) == (0, "")
    assert out.splitlines() == ["State: IDLE | Mode: assistant | Persona: ON | Loop: INACTIVE",
                                SETTINGS_LINE]


def test_persona_json_carries_persona_settings(capsys, tmp_path):
    rc, out, _ = _persona(capsys, tmp_path, "--json")
    data = json.loads(out)
    assert rc == 0
    assert data.pop("persona_settings") == {
        "tone": "direct", "verbosity": "concise", "personality_notes": "",
        "use_knowledge_in_chat": True, "surface_pending_questions": False}
    assert data == {"state": "IDLE", "mode": "assistant", "persona": "ON", "loop": "INACTIVE"}


@pytest.mark.parametrize("profile,why", [
    (None, "unreadable"),
    ("persona: [unclosed\n", "does not parse"),
    ("strategy:\n  mode: autonomous\n", "has no persona: mapping"),
    ("persona:\n", "has no persona: mapping")])
def test_an_unreadable_or_empty_profile_is_unknown_never_defaults(capsys, tmp_path, profile, why):
    rc, out, err = _persona(capsys, tmp_path, profile=profile)
    assert rc == 1
    last = out.splitlines()[-1]
    assert last.startswith("Persona settings: unknown (") and why in last
    assert "tone=" not in out
    assert f"[session-status] persona settings: {tmp_path / 'profile.yaml'}" in err
    rc, out, _ = _persona(capsys, tmp_path, "--json", profile=profile)
    assert rc == 1 and json.loads(out)["persona_settings"] == "unknown"


def test_no_agent_dir_resolved_is_unknown(capsys):
    rc = ss.main(["--persona"], runner=_runner(), profile_path=lambda: None)
    out, err = capsys.readouterr()
    assert rc == 1 and out.splitlines()[-1].startswith("Persona settings: unknown (no agent dir")
    assert "persona settings" in err


@pytest.mark.parametrize("state", ["NO_AGENT", "UNINITIALIZED"])
def test_no_agent_or_uninitialized_is_na_and_reads_nothing(capsys, state):
    rc = ss.main(["--persona"], runner=_runner(state=(0, state + "\n", "")), profile_path=_no_profile)
    out, err = capsys.readouterr()
    assert (rc, err) == (0, "")
    assert out.splitlines()[-1] == "Persona settings: n/a"


# ───────────────────────────── --surface ─────────────────────────────

GROUPS = {"priority_review": [], "fresh_eyes": [{"id": "fe-1", "status": "pending"}],
          "others": [{"id": "q1", "status": "pending"}], "user_goals": [], "user_goal_count": 0}
GROUPS_OUT = json.dumps(GROUPS, indent=2) + "\n"


def _surface_runner(surface=(0, GROUPS_OUT, ""), calls=None, **readers):
    """The four readers plus pq-surface.sh; records every call and the surface timeout."""
    base = _runner(calls=calls, **readers)

    def run(script, *args, timeout=None):
        if script == ss.SURFACE_READER:
            if calls is not None:
                calls.append((script, *args, timeout))
            if isinstance(surface, Exception):
                raise surface
            return surface
        return base(script, *args)
    return run


def _surface(capsys, *argv, clock=None, **kw):
    extra = {"clock": clock} if clock else {}
    rc = ss.main(["--surface", *argv], runner=_surface_runner(**kw), profile_path=_no_profile, **extra)
    out, err = capsys.readouterr()
    return rc, out.strip(), err


def test_surface_prints_pq_surface_output_verbatim(capsys):
    calls = []
    rc, out, err = _surface(capsys, calls=calls)
    assert (rc, err) == (0, "")
    assert out == "State: IDLE | Mode: assistant | Persona: ON | Loop: INACTIVE\nsurface:\n" + GROUPS_OUT.strip()
    surface_calls = [c for c in calls if c[0] == ss.SURFACE_READER]
    assert len(surface_calls) == 1 and surface_calls[0][1] == "--user-goals"
    assert 0 < surface_calls[0][2] <= ss.SURFACE_BUDGET


def test_surface_json_carries_the_parsed_groups(capsys):
    rc, out, _ = _surface(capsys, "--json")
    data = json.loads(out)
    assert rc == 0 and data.pop("surface") == GROUPS and "surface_why" not in data
    assert data == {"state": "IDLE", "mode": "assistant", "persona": "ON", "loop": "INACTIVE"}


def test_surface_follows_the_persona_line(capsys, tmp_path):
    path = tmp_path / "profile.yaml"
    path.write_text(PROFILE, encoding="utf-8")
    rc = ss.main(["--persona", "--surface"], runner=_surface_runner(), profile_path=lambda: path)
    lines = capsys.readouterr().out.splitlines()
    assert rc == 0 and lines[1] == SETTINGS_LINE and lines[2] == "surface:"


@pytest.mark.parametrize("readers,why", [
    ({"state": (0, "UNINITIALIZED\n", "")}, "state UNINITIALIZED"),
    ({"state": (0, "NO_AGENT\n", "")}, "state NO_AGENT"),
    ({"persona": (0, "false\n", "")}, "persona OFF")])
def test_surface_is_na_where_respond_does_not_surface(capsys, readers, why):
    calls = []
    rc, out, err = _surface(capsys, calls=calls, **readers)
    assert (rc, err) == (0, "")
    assert out.splitlines()[-1] == f"surface: n/a ({why})"
    assert all(c[0] != ss.SURFACE_READER for c in calls)
    rc, out, _ = _surface(capsys, "--json", **readers)
    assert json.loads(out)["surface"] == "n/a"


@pytest.mark.parametrize("surface,why", [
    ((2, json.dumps({"error": "pending-questions-read exit 2: PyYAML missing"}), ""), "PyYAML missing"),
    ((3, json.dumps({**GROUPS, "user_goals": None, "user_goals_error": "REFUSING: store"}), ""),
     "REFUSING: store"),
    ((124, "", "timed out after 112s"), "exited 124: timed out after 112s"),
    ((127, "", "no bash"), "exited 127: no bash"),
    ((0, "not json", ""), "output is not JSON"),
    ((0, json.dumps({"priority_review": [], "fresh_eyes": [], "others": []}), ""), "output lacks"),
    ((0, json.dumps({**GROUPS, "user_goals": None}), ""), "output lacks"),
    (RuntimeError("boom"), "not run (RuntimeError: boom)")])
def test_a_failed_surface_read_is_not_read_never_empty_and_keeps_the_exit_code(capsys, surface, why):
    rc, out, err = _surface(capsys, surface=surface)
    assert (rc, err) == (0, "")
    last = out.splitlines()[-1]
    assert last.startswith("surface: not read (") and why in last
    assert len(out.splitlines()) == 2  # the status line and the not-read line: no groups
    rc, out, err = _surface(capsys, "--json", surface=surface)
    data = json.loads(out)
    assert (rc, err) == (0, "") and data["surface"] == "not read" and why in data["surface_why"]


def test_a_failed_session_read_keeps_exit_1_and_is_not_surfaced(capsys):
    calls = []
    rc, out, err = _surface(capsys, calls=calls, persona=(1, "", "boom"))
    assert rc == 1 and "session-persona-get.sh exited 1: boom" in err
    assert out.splitlines()[-1] == "surface: not read (state or persona unknown)"
    assert all(c[0] != ss.SURFACE_READER for c in calls)
    rc, _, _ = _surface(capsys, persona=(1, "", "boom"), surface=(2, "{}", ""))
    assert rc == 1


def test_surface_timeout_is_what_is_left_of_the_budget(capsys):
    ticks = iter([1000.0, 1007.5])
    calls = []
    rc, _, _ = _surface(capsys, calls=calls, clock=lambda: next(ticks))
    assert rc == 0
    assert [c[2] for c in calls if c[0] == ss.SURFACE_READER] == [ss.SURFACE_BUDGET - 7.5]
    ticks = iter([1000.0, 1000.0 + ss.SURFACE_BUDGET - ss.SURFACE_MIN + 1])
    calls = []
    rc, out, err = _surface(capsys, calls=calls, clock=lambda: next(ticks))
    assert (rc, err) == (0, "")
    assert out.splitlines()[-1] == f"surface: not read (9s left of the {ss.SURFACE_BUDGET}s budget)"
    assert all(c[0] != ss.SURFACE_READER for c in calls)


# ───────────────────────────── wrapper and skill ─────────────────────────────

def test_wrapper_follows_the_repo_pattern():
    sh = CORE_SCRIPTS / "session-status.sh"
    lines = sh.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert "set -euo pipefail" in lines
    assert 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"' in lines
    assert 'cd "$PROJECT_ROOT"' in lines
    assert 'source "$CORE_ROOT/scripts/_platform.sh"' in lines
    assert lines[-1] == 'exec python3 "$CORE_ROOT/scripts/session-status.py" "$@"'
    if os.name != "nt":
        assert os.stat(sh).st_mode & 0o111
        assert not os.stat(CORE_SCRIPTS / "session-status.py").st_mode & 0o111


def test_respond_reads_the_session_once():
    text = (REPO / ".claude" / "skills" / "respond" / "SKILL.md").read_text(encoding="utf-8")
    step1 = text[text.index("## Step 1: Persona Gate"):text.index("## Step 3a")]
    assert "session-status.sh" in step1
    for reader in ("session-persona-get.sh", "session-state-get.sh", "session-mode-get.sh"):
        assert reader not in step1
    step4 = text[text.index("## Step 4: Knowledge Search"):text.index("## Step 5.0")]
    assert "session-mode-get.sh" not in step4


def test_respond_takes_persona_settings_from_step_1():
    """Steps 3a and 3b no longer Read profile.yaml; Step 1's line says how to redo a failed read."""
    text = (REPO / ".claude" / "skills" / "respond" / "SKILL.md").read_text(encoding="utf-8")
    step1 = text[text.index("## Step 1: Persona Gate"):text.index("## Step 2")]
    assert "session-status.sh --persona" in step1 and "`Persona settings:`" in step1
    assert "`unknown`: stderr names the failed read; redo it." in step1
    steps3 = text[text.index("## Step 3a"):text.index("## Step 3c")]
    assert "profile.yaml" not in steps3
    assert steps3.count("Use Step 1's persona settings (tone, verbosity)") == 2


def test_respond_takes_step_4b_groups_from_step_1():
    """Step 1 reads the groups; Step 4b runs pq-surface.sh itself only when they were not read."""
    text = (REPO / ".claude" / "skills" / "respond" / "SKILL.md").read_text(encoding="utf-8")
    step1 = text[text.index("## Step 1: Persona Gate"):text.index("## Step 2")]
    assert "session-status.sh --persona --surface" in step1 and "`surface:`" in step1
    block = text[text.index("### Priority Review Surfacing"):text.index("### Fresh-Eyes Review Surfacing")]
    assert "Step 1's `surface:` block" in block
    assert "`surface: not read` or none: Bash: `bash core/scripts/pq-surface.sh --user-goals`" in block


# ───────────────────── the real readers, in a tmp project root ─────────────────────

needs_bash = pytest.mark.skipif(
    not (os.path.isfile(BASH) or shutil.which(BASH)), reason="needs a resolvable bash")

_COPY = ["session-status.sh", "session-status.py", "session-state-get.sh",
         "session-mode-get.sh", "session-persona-get.sh", "session-signal-exists.sh",
         "session.py", "_paths.sh", "_platform.sh", "_paths.py", "_path_helpers.py",
         "_resolve_agent_from_sid.py", "_session_binding.py", "_agents.py",
         "_runtime_bash.py"]


@pytest.fixture
def repo(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in _COPY:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    agent_dir = tmp_path / "agents" / AGENT
    (agent_dir / "session").mkdir(parents=True)
    (tmp_path / "w").mkdir()
    (tmp_path / "m").mkdir()
    (agent_dir / "local-paths.conf").write_text(
        f"WORLD_PATH={(tmp_path / 'w').as_posix()}\nMETA_PATH={(tmp_path / 'm').as_posix()}\n",
        encoding="utf-8")
    return tmp_path


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
            for p in (root / "agents").rglob("*") if p.is_file()}


def _status(root: Path, *args, agent: str | None = AGENT):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "BODY_"))}
    env["STORAGE_BACKEND"] = "local"
    if agent:
        env["MIND_AGENT"] = agent
    p = subprocess.run([BASH, (root / "core" / "scripts" / "session-status.sh").as_posix(), *args],
                       env=env, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout.strip(), p.stderr


@needs_bash
def test_real_readers_set_files(repo):
    session = repo / "agents" / AGENT / "session"
    (session / "agent-state").write_text("RUNNING\n", encoding="utf-8")
    (session / "agent-mode").write_text("autonomous\n", encoding="utf-8")
    (session / "persona-active").write_text("false\n", encoding="utf-8")
    (session / "loop-active").write_text("", encoding="utf-8")
    before = _snapshot(repo)
    rc, out, err = _status(repo)
    assert (rc, out) == (0, "State: RUNNING | Mode: autonomous | Persona: OFF | Loop: ACTIVE"), err
    rc, out, err = _status(repo, "--json")
    assert rc == 0 and json.loads(out)["persona"] == "OFF", err
    assert _snapshot(repo) == before


@needs_bash
def test_real_readers_absent_files(repo):
    before = _snapshot(repo)
    rc, out, err = _status(repo)
    assert (rc, out) == (0, "State: UNINITIALIZED | Mode: reader | Persona: unset | Loop: INACTIVE"), err
    assert _snapshot(repo) == before


@needs_bash
def test_real_readers_persona(repo):
    """The real readers plus --persona: the bound agent's profile.yaml, nothing written."""
    session = repo / "agents" / AGENT / "session"
    (session / "agent-state").write_text("IDLE\n", encoding="utf-8")
    (repo / "agents" / AGENT / "profile.yaml").write_text(PROFILE, encoding="utf-8")
    before = _snapshot(repo)
    rc, out, err = _status(repo)
    assert (rc, out) == (0, "State: IDLE | Mode: reader | Persona: unset | Loop: INACTIVE"), err
    rc, out, err = _status(repo, "--persona")
    assert (rc, out.splitlines()[-1]) == (0, SETTINGS_LINE), err
    assert _snapshot(repo) == before
    (repo / "agents" / AGENT / "profile.yaml").unlink()
    before = _snapshot(repo)
    rc, out, err = _status(repo, "--persona")
    assert rc == 1 and out.splitlines()[-1].startswith("Persona settings: unknown ("), err
    assert _snapshot(repo) == before


@needs_bash
def test_real_readers_no_agent(repo):
    before = _snapshot(repo)
    rc, out, err = _status(repo, agent=None)
    assert (rc, out) == (0, "State: NO_AGENT | Mode: NO_AGENT | Persona: no_agent | Loop: NO_AGENT"), err
    assert _snapshot(repo) == before
