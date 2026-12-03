"""postcompact-observer-restore.py -- the observer re-prime wired beside the runner guard ().

An assistant or reader session primes once, at its start. Autocompact drops that, and the
runner guard in postcompact-restore.sh (kept exactly as it was, after the 2026-05-10 incident
in which an assistant entered the loop) sent such a session nothing. These tests pin BOTH axes,
because a suite that only checks "the observer gets a banner" is passed perfectly by an
implementation that hands the same banner to the runner, or the runner's imperative to the
observer (guard-2319):

  - ACCEPT: an observer bound reader or assistant gets a bounded banner carrying its binding,
    its lifted mode contract and the fixed read-only re-prime directive.
  - REFUSE: the runner and a worker Body still reach the runner restore (a stub that prints a
    marker) and receive no observer banner; the banner never carries a runner imperative; a
    session with no observer mode gets nothing; and every failure leaves the old silent exit 0.

Production shape (guard-920): the hook gets ONE thing, a JSON object on stdin carrying
session_id, and inherits NO env vars. The hook tests replicate that literally, in a tmp tree
holding verbatim copies of the real shell, the real new script and the real mode files; only
the exec target postcompact-restore.py is stubbed, so reaching it IS the runner-restore signal.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
REPO = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

AGENT = "observeragent"
RUNNER_SID = "sid-runner-0001"
BODY_SID = "sid-body-0002"
OBSERVER_SID = "sid-observer-0003"
MARKER = "STUB-RUNNER-RESTORE-REACHED"

_COPY = [
    "postcompact-restore.sh",
    "postcompact-observer-restore.py",
    "_paths.sh",
    "_platform.sh",
    "_resolve_agent_from_sid.py",
    "_session_binding.py",
    "_agents.py",
    "_paths.py",
    "_path_helpers.py",  # _paths.py imports it lazily; the observer script imports _paths
]

# Every marker of the runner's / worker's resume banner. The observer banner may NAME a
# prohibition ("Never invoke Skill(aspirations)"), so those names are not in this list.
RUNNER_IMPERATIVES = [
    "Resume execution on THIS goal",
    "IN-FLIGHT GOAL",
    "continue the worker loop",
    "autonomous-loop-dynamic",
    "ScheduleWakeup",
    "worker Body",
]

pytestmark = pytest.mark.skipif(
    not (os.path.isfile(BASH) or shutil.which(BASH)),
    reason="needs a resolvable bash (checked via the same _bash_helpers.BASH the tests invoke)",
)

_SPEC = importlib.util.spec_from_file_location(
    "postcompact_observer_restore", CORE_SCRIPTS / "postcompact-observer-restore.py"
)
obs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(obs)


@pytest.fixture
def fake_repo(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in _COPY:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    # The ONLY stub: the runner restore. Reaching it means the guard admitted the session.
    (scripts / "postcompact-restore.py").write_text(
        "print('%s')\n" % MARKER, encoding="utf-8"
    )
    # The REAL mode files: the contract is lifted from them, never copied into the script.
    modes = tmp_path / "core" / "config" / "modes"
    modes.mkdir(parents=True)
    for mode in ("assistant", "reader"):
        shutil.copy2(REPO / "core" / "config" / "modes" / (mode + ".md"), modes / (mode + ".md"))

    agent_dir = tmp_path / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "self.md").write_text("# Self\n", encoding="utf-8")
    world, meta = tmp_path / "w", tmp_path / "m"
    world.mkdir()
    meta.mkdir()
    (agent_dir / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (world, meta), encoding="utf-8"
    )
    _state(tmp_path, "IDLE", "assistant")
    return tmp_path


def _state(root, agent_state, agent_mode, runner_sid=None):
    d = root / _paths.AGENTS_PARENT_DIR / AGENT / "session"
    (d / "agent-state").write_text(agent_state + "\n", encoding="utf-8")
    (d / "agent-mode").write_text(agent_mode + "\n", encoding="utf-8")
    rsid = d / "running-session-id"
    if runner_sid is None:
        rsid.unlink(missing_ok=True)
    else:
        rsid.write_text(runner_sid + "\n", encoding="utf-8")


def _bind(root, sid, mode, fork_wm=False):
    d = root / _paths.AGENTS_PARENT_DIR / AGENT / _paths.SESSIONS_DIRNAME / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "binding.yaml").write_text(
        "session_id: %s\nagent: %s\nmode: %s\n"
        "started_at: '2026-10-31T07:00:00'\nstarted_by: claude-code\n" % (sid, AGENT, mode),
        encoding="utf-8",
    )
    if fork_wm:
        (d / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    return d


def _run(root, sid):
    """The hook exactly as the harness runs it: JSON on stdin, no MIND_* env."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    return subprocess.run(
        # BASH, never a bare "bash" (guard-580); .as_posix() (guard-581).
        [BASH, (root / "core" / "scripts" / "postcompact-restore.sh").as_posix()],
        input=json.dumps({"session_id": sid, "source": "compact"}),
        capture_output=True, text=True, env=env, timeout=60,
    )


# ----------------------------------------------------------------- ACCEPT axis


def test_assistant_observer_gets_the_banner_and_not_the_runner_restore(fake_repo):
    _bind(fake_repo, OBSERVER_SID, "assistant")
    r = _run(fake_repo, OBSERVER_SID)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "CONTEXT RESTORED (post-compaction, assistant session)" in out
    assert MARKER not in out
    # Binding, read from the session's own files rather than a summary.
    assert "agent:          " + AGENT in out and "session:        " + OBSERVER_SID in out
    assert "agent state:    IDLE" in out
    # The contract is the REAL mode file's text, lifted at run time.
    for heading in ("## Write Permissions", "## Retrieval-First", "## Loop Restrictions", "## Interaction Rules"):
        assert heading in out
    # The fixed re-prime set, with Self by absolute path.
    assert "Read " + str(fake_repo / "agents" / AGENT / "self.md") in out
    assert "bash core/scripts/reasoning-bank-read.sh --recent" in out
    assert "bash core/scripts/guardrail-manifest.sh --critical-only" in out


def test_reader_observer_gets_the_reader_contract_and_the_same_reads(fake_repo):
    _state(fake_repo, "IDLE", "reader")
    _bind(fake_repo, OBSERVER_SID, "reader")
    out = _run(fake_repo, OBSERVER_SID).stdout
    assert "CONTEXT RESTORED (post-compaction, reader session)" in out
    for heading in ("## Write Restrictions", "## Loop Restrictions", "## Retrieval", "## Escalation"):
        assert heading in out
    assert "## Write Permissions" not in out, "the assistant contract leaked into a reader banner"
    assert "bash core/scripts/guardrail-manifest.sh --critical-only" in out


def test_observer_beside_a_running_loop_is_told_it_is_an_observer(fake_repo):
    """The agent-wide mode file says autonomous (it is the runner's); the observer's OWN
    binding says assistant and wins."""
    _state(fake_repo, "RUNNING", "autonomous", runner_sid=RUNNER_SID)
    _bind(fake_repo, OBSERVER_SID, "assistant")
    out = _run(fake_repo, OBSERVER_SID).stdout
    assert "post-compaction, assistant session" in out
    assert "agent state:    RUNNING" in out
    assert "OBSERVER beside it" in out and "make no agent-state, agent-mode or signal writes" in out
    assert MARKER not in out


def test_a_stopped_runner_session_takes_the_agent_wide_mode(fake_repo):
    """/stop on the reducer path sets the agent-wide mode and leaves the session's binding
    at 'autonomous'; that session is now an assistant and must be treated as one."""
    _state(fake_repo, "IDLE", "assistant")
    _bind(fake_repo, OBSERVER_SID, "autonomous")
    out = _run(fake_repo, OBSERVER_SID).stdout
    assert "post-compaction, assistant session" in out


def test_an_absent_agent_mode_file_reads_as_reader(fake_repo):
    """Disk default is reader (CLAUDE.md; session-mode-get.sh). An IDLE agent with no
    agent-mode file, and a binding that does not say, gets the reader banner."""
    (fake_repo / _paths.AGENTS_PARENT_DIR / AGENT / "session" / "agent-mode").unlink()
    _bind(fake_repo, OBSERVER_SID, "autonomous")
    out = _run(fake_repo, OBSERVER_SID).stdout
    assert "post-compaction, reader session" in out


# ----------------------------------------------------------------- REFUSE axis


def test_runner_still_reaches_the_runner_restore_and_gets_no_observer_banner(fake_repo):
    """The guard is untouched. The runner's binding is deliberately 'assistant' here: were the
    observer path reachable for a runner, the banner would appear and this would fail."""
    _state(fake_repo, "RUNNING", "autonomous", runner_sid=RUNNER_SID)
    _bind(fake_repo, RUNNER_SID, "assistant")
    out = _run(fake_repo, RUNNER_SID).stdout
    assert MARKER in out
    assert "CONTEXT RESTORED (post-compaction, assistant session)" not in out


def test_worker_body_still_reaches_the_runner_restore_and_gets_no_observer_banner(fake_repo):
    _state(fake_repo, "RUNNING", "autonomous", runner_sid=RUNNER_SID)
    _bind(fake_repo, BODY_SID, "assistant", fork_wm=True)
    out = _run(fake_repo, BODY_SID).stdout
    assert MARKER in out
    assert "post-compaction, assistant session" not in out


def test_a_session_with_no_observer_mode_gets_nothing(fake_repo):
    """A worker box is IDLE + autonomous by design; a session there bound autonomous that
    lost its forked WM is not an observer and must not be told it is one."""
    _state(fake_repo, "IDLE", "autonomous")
    _bind(fake_repo, OBSERVER_SID, "autonomous")
    r = _run(fake_repo, OBSERVER_SID)
    assert r.returncode == 0 and r.stdout == ""


def test_the_agent_wide_mode_does_not_speak_while_a_loop_is_running(fake_repo):
    """On a RUNNING agent the agent-wide file is the runner's, so an autonomous-bound
    non-runner session gets nothing even if that file happens to read 'assistant'."""
    _state(fake_repo, "RUNNING", "assistant", runner_sid=RUNNER_SID)
    _bind(fake_repo, OBSERVER_SID, "autonomous")
    r = _run(fake_repo, OBSERVER_SID)
    assert r.returncode == 0 and r.stdout == ""


def test_an_unbound_sid_gets_nothing(fake_repo):
    r = _run(fake_repo, "sid-never-bound-9999")
    assert r.returncode == 0 and r.stdout == ""


@pytest.mark.parametrize("mode,agent_state,runner", [
    ("assistant", "IDLE", None),
    ("reader", "IDLE", None),
    ("assistant", "RUNNING", RUNNER_SID),
])
def test_the_banner_never_carries_a_runner_imperative(fake_repo, mode, agent_state, runner):
    _state(fake_repo, agent_state, "autonomous" if runner else mode, runner_sid=runner)
    _bind(fake_repo, OBSERVER_SID, mode)
    out = _run(fake_repo, OBSERVER_SID).stdout
    assert "NOT A LOOP" in out
    for marker in RUNNER_IMPERATIVES:
        assert marker not in out, marker


def test_the_session_start_sync_is_not_replayed_on_every_compaction(fake_repo):
    """assistant.md opens with a step that RUNS a fetch-and-merge. The lift is an allowlist so
    that step never rides a restore."""
    _bind(fake_repo, OBSERVER_SID, "assistant")
    out = _run(fake_repo, OBSERVER_SID).stdout
    assert "Session-Start Sync" not in out and "iteration-push" not in out


def test_every_directed_command_is_a_read(fake_repo):
    _bind(fake_repo, OBSERVER_SID, "assistant")
    out = _run(fake_repo, OBSERVER_SID).stdout
    commands = re.findall(r"^\s+\d\. Bash: (.+)$", out, flags=re.M)
    assert len(commands) == 2, commands
    for cmd in commands:
        script = cmd.split()[1]  # "bash <script> <flags>"
        assert script in ("core/scripts/reasoning-bank-read.sh", "core/scripts/guardrail-manifest.sh"), cmd
        assert (REPO / script).is_file(), "the banner names a script that does not exist: " + script
        assert not re.search(r"-(add|set|update|move|write)\b|wm-", cmd), cmd


# --------------------------------------------------------------- fail-open axis


def test_a_missing_observer_script_is_the_old_silent_exit(fake_repo):
    (fake_repo / "core" / "scripts" / "postcompact-observer-restore.py").unlink()
    _bind(fake_repo, OBSERVER_SID, "assistant")
    r = _run(fake_repo, OBSERVER_SID)
    assert r.returncode == 0 and r.stdout == ""
    # Skipped, not attempted: an attempt would print the interpreter's "can't open file".
    assert "postcompact-observer-restore" not in r.stderr, r.stderr


def test_the_script_itself_exits_zero_when_an_import_fails(fake_repo):
    """The hook's `|| true` is the second net, not the first: the script fails open on its own.
    A dependency missing from the tree is the failure this fixture hit by accident."""
    (fake_repo / "core" / "scripts" / "_path_helpers.py").unlink()
    _bind(fake_repo, OBSERVER_SID, "assistant")
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.update(MIND_AGENT=AGENT, MIND_SID=OBSERVER_SID)
    r = subprocess.run(
        [sys.executable, (fake_repo / "core" / "scripts" / "postcompact-observer-restore.py").as_posix()],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert r.returncode == 0 and r.stdout == ""
    assert "ModuleNotFoundError" in r.stderr, r.stderr


def test_a_crashing_observer_script_cannot_fail_the_hook(fake_repo):
    (fake_repo / "core" / "scripts" / "postcompact-observer-restore.py").write_text(
        "import sys\nsys.stderr.write('boom\\n')\nsys.exit(7)\n", encoding="utf-8"
    )
    _bind(fake_repo, OBSERVER_SID, "assistant")
    r = _run(fake_repo, OBSERVER_SID)
    assert r.returncode == 0 and r.stdout == ""
    assert "boom" in r.stderr, "a failure must stay visible in the hook log, not be swallowed"


def test_an_unreadable_mode_file_still_emits_the_banner_without_a_contract(fake_repo):
    shutil.rmtree(fake_repo / "core" / "config" / "modes")
    _bind(fake_repo, OBSERVER_SID, "assistant")
    r = _run(fake_repo, OBSERVER_SID)
    assert r.returncode == 0
    assert "post-compaction, assistant session" in r.stdout and "MODE CONTRACT" not in r.stdout
    assert "mode file unreadable" in r.stderr


def test_a_missing_self_drops_that_read_and_says_so(fake_repo):
    (fake_repo / "agents" / AGENT / "self.md").unlink()
    _bind(fake_repo, OBSERVER_SID, "assistant")
    out = _run(fake_repo, OBSERVER_SID).stdout
    assert "(no self.md found for this agent)" in out
    # The lifted contract says "Read the node file", so test the NUMBERED directive lines.
    assert not re.search(r"^\s+\d\. Read ", out, flags=re.M)
    assert "reasoning-bank-read.sh --recent" in out


# ------------------------------------------------------------ bound and pins


@pytest.mark.parametrize("mode", ["assistant", "reader"])
def test_the_banner_is_bounded_with_the_real_mode_files(fake_repo, mode):
    _state(fake_repo, "IDLE", mode)
    _bind(fake_repo, OBSERVER_SID, mode)
    n = len(_run(fake_repo, OBSERVER_SID).stdout.encode("utf-8"))
    # Contract cap plus the fixed parts (about 2 KB); the real banner is well under the cap.
    assert 1_500 < n <= obs.CONTRACT_CAP_BYTES + 3_000, n


def test_an_oversize_contract_is_clipped_on_a_line_boundary_and_the_fixed_parts_survive(tmp_path):
    # Rows of VARYING length, and a self-check on the fixture: with fixed-length rows a byte
    # cut can land exactly on a line end, where "cut on a line boundary" and "cut anywhere"
    # are the same string and the test could not tell them apart (a mutation proof said so).
    huge = "## Write Permissions\n" + "".join(
        "row %05d of a section that grew%s\n" % (i, "!" * (i % 5)) for i in range(5_000))
    (tmp_path / "assistant.md").write_text(huge, encoding="utf-8")
    marker_len = len("... (contract clipped; read core/config/modes/assistant.md for the rest)")
    room = obs.CONTRACT_CAP_BYTES - marker_len - 1
    assert b"\n" not in huge.encode("utf-8")[room - 1:room + 1], "fixture degenerate: the naive cut is on a line end"
    contract = obs.contract_text("assistant", str(tmp_path))
    assert len(contract.encode("utf-8")) <= obs.CONTRACT_CAP_BYTES
    assert contract.endswith("read core/config/modes/assistant.md for the rest)")
    last = contract.rsplit("\n", 1)[0].splitlines()[-1]
    assert re.fullmatch(r"row \d{5} of a section that grew!{0,4}", last), "the clip must land on a whole line: %r" % last
    banner = obs.render_banner("a", "s", "assistant", "IDLE", "/p/self.md", contract)
    assert "NOT A LOOP" in banner and "guardrail-manifest.sh --critical-only" in banner


@pytest.mark.parametrize("cap", [40, 77, 120, 333])
def test_clip_never_exceeds_the_cap_in_utf8_bytes(cap):
    text = "\n".join("lïne %d — ünïcode ✓" % i for i in range(60))
    marker = "... (clipped)"
    out = obs.clip(text, cap, marker)
    assert len(out.encode("utf-8")) <= cap
    assert out.endswith(marker)


@pytest.mark.parametrize("binding,state,wide,want", [
    ("assistant", "IDLE", "autonomous", "assistant"),
    ("reader", "RUNNING", "autonomous", "reader"),
    ("ASSISTANT", "IDLE", "reader", "assistant"),
    ("autonomous", "IDLE", "assistant", "assistant"),
    ("autonomous", "IDLE", "reader", "reader"),
    ("autonomous", "IDLE", "autonomous", None),
    ("autonomous", "RUNNING", "assistant", None),
    (None, "IDLE", "reader", "reader"),
    (None, "RUNNING", "reader", None),
    ("", "UNINITIALIZED", "assistant", None),
    ("bogus", "IDLE", "bogus", None),
])
def test_effective_mode_table(binding, state, wide, want):
    assert obs.effective_mode(binding, state, wide) == want


def test_extract_sections_matches_by_prefix_in_the_order_asked_and_names_what_is_missing():
    md = "# T\n\n## Alpha one\na\n\n## Beta\nb\n\n## Alpha two\nc\n"
    found, missing = obs.extract_sections(md, ("Beta", "Alpha", "Gamma"))
    assert found == ["## Beta\nb", "## Alpha one\na"]
    assert missing == ["Gamma"]


@pytest.mark.parametrize("mode", ["assistant", "reader"])
def test_the_mode_files_still_carry_every_section_the_lift_names(mode):
    """A renamed heading would silently thin a banner; here it is a red test instead."""
    md = (REPO / "core" / "config" / "modes" / (mode + ".md")).read_text(encoding="utf-8")
    found, missing = obs.extract_sections(md, obs.MODE_SECTIONS[mode])
    assert missing == [] and len(found) == len(obs.MODE_SECTIONS[mode])


def test_the_reprime_reads_are_pinned_to_the_surfaces_they_share_with_the_worker_loop():
    """One light prime, several call sites (guard-2676): every read this banner directs is a
    surface the worker loop's Phase -0.5 or /prime already uses, so a change at the source
    fails here instead of drifting silently."""
    worker = (REPO / ".claude" / "skills" / "worker-loop" / "SKILL.md").read_text(encoding="utf-8")
    # Since 2026-12-01 the worker reads both recency surfaces through one call, as
    # session deltas (light-prime-recency.sh); the surfaces themselves are unchanged.
    recency = (REPO / "core" / "scripts" / "light-prime-recency.sh").read_text(encoding="utf-8")
    assert "Bash: bash core/scripts/light-prime-recency.sh" in worker
    assert '"$SCRIPT_DIR/reasoning-bank-read.sh" --recent' in recency
    assert "agents/$MIND_AGENT/self.md" in worker
    assert '"$SCRIPT_DIR/guardrail-manifest.sh" --session-delta' in recency
    assert obs.REPRIME_READS[0] == "Read {self_path}"
    assert obs.REPRIME_READS[1] == "Bash: bash core/scripts/reasoning-bank-read.sh --recent"
    # The third read is the same component the worker calls, in the bounded mode inside it.
    assert obs.REPRIME_READS[2] == "Bash: bash core/scripts/guardrail-manifest.sh --critical-only"
    manifest_sh = (REPO / "core" / "scripts" / "guardrail-manifest.sh").read_text(encoding="utf-8")
    manifest_py = (REPO / "core" / "scripts" / "guardrail_manifest.py").read_text(encoding="utf-8")
    assert "--critical-only" in manifest_sh and '"--critical-only"' in manifest_py
