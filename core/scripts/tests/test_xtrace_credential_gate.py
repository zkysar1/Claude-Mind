"""Tests for the guard-2846 xtrace/credential defense ().

Covers the shared predicate, the Layer-A gate through main() with real hook
payloads, and the Layer-C detective's lane classification.

THE GOAL'S OWN VERIFY CLAUSE IS THE SPINE, quoted: "a command combining an
xtrace flag with a credential-sourcing wrapper is refused, AND the same command
with the override token is allowed and logged. Do NOT verify by checking the
gate file exists -- a presence check passes forever on a gate that never fires."
So every test here drives BEHAVIOUR: nothing asserts that a file is present.

The fixture builds its own script tree rather than pointing at the live world,
so the suite cannot go green or red because of what this deployment happens to
have installed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
GATE = CORE_SCRIPTS / "xtrace-credential-gate.py"
AUDIT = CORE_SCRIPTS / "xtrace-credential-audit.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pred = _load("xcred_pred", CORE_SCRIPTS / "_xtrace_credential_predicate.py")


def _tree(tmp: Path):
    """A miniature two-tier script tree mirroring the real shapes.

    loader        -- exports secrets (the `_env.sh` role)
    wrapper       -- sources the loader via the $(dirname ...) idiom, the
                     DOMINANT real form and the one a path-parsing extractor
                     silently drops
    deep          -- sources the wrapper (transitive, one hop further)
    plain         -- sources nothing dangerous
    pathconf      -- named _paths.sh and sources a credential file: the
                     path-config exception
    pathconf_user -- sources pathconf, so it must stay clear too
    """
    d = tmp / "scripts"
    d.mkdir(parents=True)
    (d / "_env.sh").write_text("export SECRET_TOKEN=abc\n", encoding="utf-8")
    (d / "wrapper.sh").write_text(
        '#!/usr/bin/env bash\nsource "$(dirname "${BASH_SOURCE[0]}")/_env.sh"\naws "$@"\n',
        encoding="utf-8")
    (d / "deep.sh").write_text(
        '#!/usr/bin/env bash\nsource "$(dirname "${BASH_SOURCE[0]}")/wrapper.sh"\n',
        encoding="utf-8")
    (d / "plain.sh").write_text("#!/usr/bin/env bash\necho hello\n", encoding="utf-8")
    (d / "_paths.sh").write_text(
        '#!/usr/bin/env bash\n. "$_MD_DIR/.env.local"\n', encoding="utf-8")
    (d / "pathconf_user.sh").write_text(
        '#!/usr/bin/env bash\nsource "$(dirname "$0")/_paths.sh"\n', encoding="utf-8")
    return d


def _off(cmd, d):
    return pred.offending(cmd, str(d.parent), [str(d)])


# ---- predicate: the true-positive side -----------------------------------


def test_xtrace_on_credential_wrapper_is_offending():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert _off(f"bash -x {d}/wrapper.sh s3 ls", d)


def test_dominant_dirname_idiom_is_seen():
    """The wrapper sources via `$(dirname ...)`. A path-parsing extractor stops
    at the first whitespace, sees `"$(dirname`, and drops it -- measured as a
    48% undercount that omitted every canonical credential wrapper."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert "$(dirname" in (d / "wrapper.sh").read_text(encoding="utf-8")
        assert pred.script_reaches_loader(str(d / "wrapper.sh"))


def test_transitive_one_hop_further_is_reached():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert pred.script_reaches_loader(str(d / "deep.sh"))
        assert _off(f"bash -x {d}/deep.sh", d)


def test_every_xtrace_door_is_covered():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        for cmd in (
            f"bash -x {d}/wrapper.sh",
            f"bash -eux {d}/wrapper.sh",
            f"sh -x {d}/wrapper.sh",
            f"bash -o xtrace {d}/wrapper.sh",
            f"set -x; {d}/wrapper.sh",
            f"SHELLOPTS=xtrace bash {d}/wrapper.sh",
            f"export SHELLOPTS=xtrace; bash {d}/wrapper.sh",
            f"BASH_XTRACEFD=3 bash {d}/wrapper.sh",
        ):
            assert _off(cmd, d), f"missed xtrace door: {cmd}"


# ---- predicate: the false-positive side ----------------------------------


def test_common_dash_x_commands_are_not_flagged():
    """`tar -x`, `grep -x`, `chmod -x`, `test -x`, `unzip -x` are common and
    harmless. Flagging them makes the gate a nuisance, and a nuisance gate gets
    switched off -- which is the failure this whole goal is about."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        for cmd in ("tar -xzf a.tar.gz", "grep -x pat f", "chmod -x s.sh",
                    "test -x s.sh", "unzip -x a.zip", "echo bashful -x"):
            assert not _off(cmd, d), f"false positive: {cmd}"


def test_set_plus_x_disables_and_must_not_match():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert not _off(f"set +x; {d}/wrapper.sh", d)


def test_credential_script_without_xtrace_is_allowed():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert not _off(f"bash {d}/wrapper.sh s3 ls", d)


def test_xtrace_on_non_credential_script_is_allowed():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert not _off(f"bash -x {d}/plain.sh", d)


def test_path_config_exception_and_its_dependents_stay_clear():
    """_paths.sh sources a credential FILE but holds path config, and 496 of 930
    scripts source it. Counting it takes the blocked population from 3.9% to
    63% -- a gate that refuses xtrace on essentially everything."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert not pred.script_reaches_loader(str(d / "_paths.sh"))
        assert not _off(f"bash -x {d}/_paths.sh", d)
        assert not _off(f"bash -x {d}/pathconf_user.sh", d)


def test_override_construct_allows_the_offending_command():
    """An INVOCATION suppresses: token + `=` + a non-empty quoted reason."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert _off(f"bash -x {d}/wrapper.sh s3 ls", d), "control: offending without the token"
        assert not _off(
            f'{pred.OVERRIDE_TOKEN}="tracing the gate itself" bash -x {d}/wrapper.sh s3 ls', d)


def test_merely_naming_the_override_does_NOT_suppress():         # noqa: N802 - 
    """REGRESSION (). `OVERRIDE_TOKEN in command` read a MENTION as an
    invocation, so a trailing comment -- or a runbook explaining the bypass --
    silently disarmed a credential-facing gate.

    Arm B's suffix is the goal's measured fixture verbatim:
        `  # do not reach for XTRACE_CREDENTIAL_GATE_OVERRIDE here`
    The command it decorates is this suite's hermetic tree rather than the goal's
    live `bash -x core/scripts/liveness-check.sh --agent alpha --json`, because
    this file's contract is that no test may go green or red on what a deployment
    happens to have installed. The non-vacuousness arm A was chosen for is
    preserved by asserting arm A in the same test, which is stronger: it cannot
    go vacuous as the live tree changes.
    """
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        bare = f"bash -x {d}/wrapper.sh s3 ls"
        assert _off(bare, d), "arm A control: must fire, or arm B proves nothing"
        mention = bare + f"  # do not reach for {pred.OVERRIDE_TOKEN} here"
        assert _off(mention, d), "arm B: a MENTION must not suppress a credential gate"


def test_override_requires_a_non_empty_quoted_reason():
    """The justification is what makes the bypass auditable, so an empty one is
    not an override. Also pins that a glued prefix cannot borrow the token."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        bare = f"bash -x {d}/wrapper.sh s3 ls"
        assert _off(f'{pred.OVERRIDE_TOKEN}="" ' + bare, d), "empty reason is not an override"
        assert _off(f'FOO_{pred.OVERRIDE_TOKEN}="why" ' + bare, d), "glued prefix must not match"
        assert not _off(f"{pred.OVERRIDE_TOKEN}='why' " + bare, d), "single quotes are valid"


def test_a_documented_construct_inside_a_heredoc_does_not_suppress():
    """FRESH-EYES REGRESSION (). The construct requirement stops a
    bare MENTION, but a runbook that writes the CORRECT invocation form into a
    heredoc is still data, not an invocation -- and it disarmed the gate for the
    command that writes it until the override test moved behind
    strip_heredoc_bodies. Same self-inflicted-by-documentation shape the goal
    was filed on, one narrowing further in."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        bare = f"bash -x {d}/wrapper.sh s3 ls"
        assert _off(bare, d), "arm A control: must fire, or this proves nothing"
        doc = (
            "cat > runbook.md <<'EOF'\n"
            f'To bypass, run {pred.OVERRIDE_TOKEN}="your reason" before the command.\n'
            "EOF\n" + bare
        )
        assert _off(doc, d), "a heredoc-documented construct must NOT suppress"


def test_override_is_not_start_anchored():
    """rb-9764: the fleet's dominant shape is `cd ... && VAR=v bash ...`. A
    start-anchored test would refuse every real invocation -- trading a silent
    bypass for a silently-unusable escape hatch."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        cmd = f'cd /tmp && {pred.OVERRIDE_TOKEN}="mid-command invocation" bash -x {d}/wrapper.sh s3 ls'
        assert not _off(cmd, d)


# ---- the env-assignment anchor (regression, found in production) ---------


def test_env_assignment_inside_a_quoted_string_is_not_a_command():
    """REGRESSION. _ENV_X matched on a bare word boundary while its four
    siblings all required command position, so the assignment matched inside
    ANY quoted string. Measured the moment the gate went live: it refused the
    command writing THIS FILE, whose only xtrace token was `SHELLOPTS=xtrace`
    inside a Python string literal."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        for quoted in ('    f"SHELLOPTS=xtrace bash {d}/wrapper.sh",',
                       '    f"BASH_XTRACEFD=3 bash {d}/w.sh",',
                       "items = ['SHELLOPTS=xtrace']"):
            assert not _off(quoted, d), f"quoted data read as a command: {quoted}"
        # ... and the anchoring lost no real invocation form:
        assert _off(f"SHELLOPTS=xtrace bash {d}/wrapper.sh", d)
        assert _off(f"export SHELLOPTS=xtrace; bash {d}/wrapper.sh", d)


# ---- heredoc bodies: data vs command -------------------------------------


def test_heredoc_written_to_a_file_is_data_not_a_command():
    """Writing a test, guardrail or convention that QUOTES the offending shape
    is not running it. A gate that refuses its own documentation cannot coexist
    with its own maintenance: it gets overridden as a reflex, and a reflex
    override is indistinguishable from no gate."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        doc = f"cat > doc.md <<'EOF'\nnever run: bash -x {d}/wrapper.sh\nEOF"
        assert not _off(doc, d)


def test_heredoc_fed_to_a_shell_is_still_a_command():
    """The evasion is closed STRUCTURALLY, so the exemption never rests on an
    argument about who would bother to use it."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        piped = f"cat <<'EOF' | bash\nset -x\n{d}/wrapper.sh\nEOF"
        direct = f"bash <<'EOF'\nbash -x {d}/wrapper.sh\nEOF"
        assert _off(piped, d), "heredoc piped into a shell IS the command"
        assert _off(direct, d), "heredoc fed to bash IS the command"


def test_a_real_xtrace_beside_a_written_heredoc_still_fires():
    """The stripping must not become a prefix that launders the rest of the
    command -- the residual outside the body is still scanned."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        mixed = (f"cat > d.md <<'EOF'\nnever do: bash -x {d}/wrapper.sh\nEOF\n"
                 f"bash -x {d}/wrapper.sh")
        assert _off(mixed, d)


def test_strip_leaves_non_heredoc_commands_untouched():
    cmd = "echo one\nbash -x s.sh\necho two"
    assert pred.strip_heredoc_bodies(cmd) == cmd


# ---- the gate, through main(), with real hook payloads -------------------


def _run_gate(command, tool_name="Bash", raw=None, env_world=None):
    payload = raw if raw is not None else json.dumps(
        {"tool_name": tool_name, "tool_input": {"command": command}})
    env = os.environ.copy()
    if env_world:
        env["WORLD_PATH"] = env_world
    return subprocess.run([sys.executable, str(GATE)], input=payload,
                          capture_output=True, text=True, timeout=30, env=env)


# A command names a path the way bash takes it: as_posix(). Bash strips the backslashes of a
# Windows str(Path), so that spelling is a command no shell can run, and the gate rightly lets
# it through (guard-581).


def test_gate_denies_the_real_leak_shape():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        proc = _run_gate(f"bash -x {d.as_posix()}/wrapper.sh s3 ls")
        assert proc.returncode == 0, "a hook must never exit non-zero"
        hs = json.loads(proc.stdout)["hookSpecificOutput"]
        assert hs["permissionDecision"] == "deny"
        reason = hs["permissionDecisionReason"]
        assert "wrapper.sh" in reason, "the deny must name the offending script"
        assert pred.OVERRIDE_TOKEN in reason, "the deny must name the escape hatch"
        # the three safe alternatives guard-2846 already lists
        assert "NAMES" in reason and "dry-run" in reason and "Read the script" in reason


def test_gate_allows_with_override_token():
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        proc = _run_gate(
            f'{pred.OVERRIDE_TOKEN}="tracing the gate itself" bash -x {d.as_posix()}/wrapper.sh s3 ls')
        assert proc.returncode == 0
        assert proc.stdout.strip() == "", "override must approve with no mutation"


def test_gate_denies_when_the_override_is_only_mentioned():
    """REGRESSION (), through the REAL hook entry point: a mention
    must still be refused. The predicate test above is the unit; this is the
    wiring, because a green predicate over a short-circuiting wrapper is exactly
    how a gate looks enabled while being off."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        proc = _run_gate(
            f"bash -x {d.as_posix()}/wrapper.sh s3 ls  # do not reach for {pred.OVERRIDE_TOKEN} here")
        assert proc.returncode == 0
        assert proc.stdout.strip(), "a mention must NOT approve"
        assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_gate_fails_open_on_garbage_stdin():
    proc = _run_gate(None, raw="not json at all")
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""


def test_gate_ignores_non_bash_tools():
    proc = _run_gate(None, raw=json.dumps(
        {"tool_name": "Read", "tool_input": {"file_path": "x"}}))
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""


def test_gate_resolves_scripts_through_world_path_env():
    """Every credential wrapper measured on this deployment lives in the
    EXTERNAL world tree, so a gate searching only core/scripts would be
    silently inert for the entire real population."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        proc = _run_gate("bash -x wrapper.sh s3 ls", env_world=str(d.parent))
        assert proc.returncode == 0
        assert proc.stdout.strip(), "a bare script name must resolve via WORLD_PATH"
        assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- how the script is NAMED: kit directories () ---------------
#
# A worker traced a kit script that sources the loader and the trace file took
# the loader's exports in plaintext. The predicate resolved the script when it
# was named by an absolute path or relative to the project root, and approved
# the two spellings a kit script is actually reached by: a relative path after
# `cd <kit> &&`, and a path led by $WORLD_PATH. Fixtures are hermetic, like the
# rest of this file; the kit mirrors audit-reports//tools/wait-window.sh.


def _kit(tmp: Path):
    """A kit directory UNDER the world tree (not in scripts/), whose script sources
    the loader through $WORLD_PATH, as the real one does. plain-wait.sh sits beside
    it and reaches no loader: the control that keeps the new resolution from
    becoming "refuse anything inside a kit"."""
    kit = tmp / "kits" / "g-115-151"
    (kit / "tools").mkdir(parents=True)
    (kit / "tools" / "wait-window.sh").write_text(
        '#!/usr/bin/env bash\nsource core/scripts/_paths.sh\n'
        'source "$WORLD_PATH/scripts/_env.sh"; export WORLD_PATH\nsleep "${1:-1}"\n',
        encoding="utf-8")
    (kit / "tools" / "plain-wait.sh").write_text(
        '#!/usr/bin/env bash\nsleep "${1:-1}"\n', encoding="utf-8")
    return kit


# The goal's eight reproduction rows. WORLD_PATH is set the way the hook has it
# (the process environment), so these rows call the predicate with no new argument
# and the two gap rows are red against the unmodified predicate, not merely errors.
_ROWS = [
    ("abs-path",             "bash -x {kit}/tools/wait-window.sh",                         True),
    ("abs-path-ex-args",     "bash -ex {kit}/tools/wait-window.sh --window 30",            True),
    ("rel-from-root",        "bash -x kits/g-115-151/tools/wait-window.sh",                True),
    ("gap1-cd-then-rel",     "cd {kit} && bash -x tools/wait-window.sh",                   True),
    ("gap2-world-path-var",  'bash -x "$WORLD_PATH/kits/g-115-151/tools/wait-window.sh"',  True),
    ("no-xtrace",            "bash {kit}/tools/wait-window.sh",                            False),
    ("kit-script-no-loader", "bash -x {kit}/tools/plain-wait.sh",                          False),
    # env-read.sh sources only _paths.sh (the path-config exception), so the gate
    # allows tracing it: NOT a valid positive control for this gate.
    ("env-read-shape",       "bash -x {scripts}/pathconf_user.sh",                         False),
]


@pytest.mark.parametrize("cmd,refused", [r[1:] for r in _ROWS], ids=[r[0] for r in _ROWS])
def test_reproduction_rows(tmp_path, monkeypatch, cmd, refused):
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    command = cmd.format(kit=kit.as_posix(), scripts=d.as_posix())   # as bash takes a path (guard-581)
    got = _off(command, d)
    assert bool(got) is refused, f"{command!r}: expected refused={refused}, got {got}"


# one-word variants of gap 1: every way a shell reaches the kit before naming the script
_CD_FORMS = [
    ("relative-dir",    "cd kits/g-115-151 && bash -x tools/wait-window.sh"),
    ("bare-name",       "cd {kit}/tools && bash -x wait-window.sh"),
    ("dot-slash",       "cd {kit} && bash -x ./tools/wait-window.sh"),
    ("quoted-dir",      'cd "{kit}" && bash -x tools/wait-window.sh'),
    ("nested-cd",       "cd {kits} && cd g-115-151 && bash -x tools/wait-window.sh"),
    ("subshell",        "(cd {kit} && bash -x tools/wait-window.sh)"),
    ("pushd",           "pushd {kit} >/dev/null && bash -x tools/wait-window.sh"),
    ("semicolon",       "cd {kit}; bash -x tools/wait-window.sh"),
    ("variable-target", 'cd "$WORLD_PATH/kits/g-115-151" && bash -x tools/wait-window.sh'),
    ("after-failed-cd", "cd /nonexistent 2>/dev/null || cd {kit} && bash -x tools/wait-window.sh"),
]


@pytest.mark.parametrize("cmd", [c[1] for c in _CD_FORMS], ids=[c[0] for c in _CD_FORMS])
def test_every_way_of_reaching_the_kit_before_naming_the_script_is_refused(tmp_path, monkeypatch, cmd):
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    command = cmd.format(kit=kit, kits=kit.parent)
    assert _off(command, d), f"a cd-led kit script went unseen: {command!r}"


# ---- : regression shapes from the one-pass cd context ------------
#
# The first one-pass cd context (replacing per-token _cd_dirs rescans) dropped
# each cd's own argument from the candidate list, so shapes like `(cd a); cd b &&
# bash -x s.sh` lost `b` and the gate approved the traced script. It also swallowed
# a cd inside a quoted argument (`cd "$(cd KIT && bash -x s.sh)"`) by matching the
# whole-text regex over the quoted span. The fix restores every step's argument and
# uses a word skeleton that masks plain-quote contents but keeps command
# substitution interiors visible, so the inner cd is matched separately.


def test_two_cd_shapes_include_each_steps_own_argument(tmp_path, monkeypatch):
    """(cd a); cd b && bash -x s.sh must see both 'a' and 'b' in the candidate
    dirs, not just the cumulative ['a/b']. The old _cd_dirs returned
    ['a/b', 'b', 'a']; the first one-pass draft returned ['a/b', 'a'],
    dropping 'b' and letting the traced script through."""
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    # Control: cd kits/ && bash -x tools/wait-window.sh — must DENY.
    assert _off("cd kits/g-115-151 && bash -x tools/wait-window.sh", d), "control: cd kit must deny"
    # Two-cd: (cd kits); cd  && bash -x tools/wait-window.sh — must DENY.
    assert _off("(cd kits); cd g-115-151 && bash -x tools/wait-window.sh", d), "two-cd: each step's arg must be in the candidate list"


def test_pushd_popd_cd_sequence_denies(tmp_path, monkeypatch):
    """pushd a; popd; cd b; bash -x s.sh — the pushd/popd leaves the shell at
    the original dir, then cd b. The candidate list must include 'b' (and the
    original dir), not just the cumulative state."""
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    assert _off("pushd kits; popd; cd g-115-151; bash -x tools/wait-window.sh", d), "pushd-popd-cd: must deny"


def test_quoted_cd_with_inner_substitution_denies(tmp_path, monkeypatch):
    """cd "$(cd KIT && bash -x s.sh)" — the inner cd KIT is inside a command
    substitution within a quoted argument. The old whole-text regex swallowed
    it; the fix masks the outer quoted span but keeps $(...) interiors visible,
    so the inner cd is matched separately and the gate denies."""
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    assert _off('cd "$(cd kits/g-115-151 && bash -x tools/wait-window.sh)"', d), "quoted-cd: inner cd must be seen"


def test_a_variable_resolves_from_the_hook_env_never_from_the_command_text(tmp_path, monkeypatch):
    """The command's own assignments are PROGRAM, not environment. Honouring them
    would let any text steer the check at a path that holds nothing, and the gate
    would approve the very trace it exists to refuse."""
    d = _tree(tmp_path)
    _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    traced = 'bash -x "$WORLD_PATH/kits/g-115-151/tools/wait-window.sh"'
    assert _off(traced, d), "control: must fire, or the steering arms below prove nothing"
    for steered in ("WORLD_PATH=/nonexistent " + traced,
                    "WORLD_PATH=/nonexistent; " + traced,
                    "export WORLD_PATH=/nonexistent; " + traced):
        assert _off(steered, d), f"command text steered the resolution away: {steered!r}"


def test_the_env_is_a_parameter_so_a_second_process_can_answer_for_itself(tmp_path, monkeypatch):
    """ moves this gate onto the daemon, whose environment is not the
    hook's. A predicate reading os.environ directly would answer for the wrong
    process, so the environment is an argument and the process's is only the default."""
    d = _tree(tmp_path)
    _kit(tmp_path)
    traced = 'bash -x "$WORLD_PATH/kits/g-115-151/tools/wait-window.sh"'
    args = (traced, str(tmp_path), [str(d)])
    monkeypatch.setenv("WORLD_PATH", "/nonexistent")
    assert not pred.offending(*args), "control: the process env points nowhere"
    assert pred.offending(*args, env={"WORLD_PATH": str(tmp_path)}), "an explicit env must win"
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    assert not pred.offending(*args, env={}), "an explicit env REPLACES the process env, never merges"
    assert pred.offending(
        'bash -x "${KIT_HOME}/tools/wait-window.sh"', str(tmp_path), [str(d)],
        env={"KIT_HOME": str(tmp_path / "kits" / "g-115-151")}), "any variable, braced, not only WORLD_PATH"


def test_resolution_does_not_over_refuse_and_unresolvable_names_fall_back(tmp_path, monkeypatch):
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    for cmd in (f"cd {kit} && bash -x tools/plain-wait.sh",                      # kit script, no loader
                'bash -x "$WORLD_PATH/kits/g-115-151/tools/plain-wait.sh"',      # same, led by a variable
                f"cd {kit} && bash tools/wait-window.sh",                         # loader, but no trace
                'bash "$WORLD_PATH/kits/g-115-151/tools/wait-window.sh"',
                f"cd {kit} && cd - && bash -x tools/plain-wait.sh"):              # `cd -` is skipped, not fatal
        assert not _off(cmd, d), f"over-refused: {cmd!r}"
    # An unresolvable name must not raise, and must keep today's basename search:
    # the wrapper lives in the search dir, so the unset prefix still finds it.
    assert _off('bash -x "$NO_SUCH_VARIABLE/wrapper.sh"', d)
    assert isinstance(_off('bash -x "${NO_SUCH_VARIABLE:-x}/tools/wait-window.sh"', d), list)


@pytest.mark.parametrize("cmd", [
    "cd {kit} && bash -x tools/wait-window.sh",
    'bash -x "$WORLD_PATH/kits/g-115-151/tools/wait-window.sh"',
], ids=["gap1-cd-then-rel", "gap2-world-path-var"])
def test_gate_denies_both_gap_rows_through_the_real_entry_point(tmp_path, cmd):
    """A green predicate over a wrapper that never reaches it is how a gate looks
    enabled while being off (see the g-115-10247 wiring test above)."""
    _tree(tmp_path)
    kit = _kit(tmp_path)
    proc = _run_gate(cmd.format(kit=kit), env_world=str(tmp_path))
    assert proc.returncode == 0, "a hook must never exit non-zero"
    assert proc.stdout.strip(), f"approved: {cmd!r}"
    hs = json.loads(proc.stdout)["hookSpecificOutput"]
    assert hs["permissionDecision"] == "deny"
    assert "wait-window.sh" in hs["permissionDecisionReason"]


# ---- how bash SPELLS a path on Windows () ----------------------
#
# Git Bash opens spellings of a path besides C:/..., and none of them reached a
# script outside the search dirs (a kit script): an MSYS drive path, which Windows
# python reads as C:\c\...; a `cd` into one; a quoted backslash path and an
# unquoted doubled-backslash one, whose drive and backslashes the token regex
# dropped; and a drive letter, which it dropped too, so the path was looked up on
# whatever drive the hook stood on. An unquoted SINGLE-backslash path stays
# allowed: bash drops a lone backslash, so it cannot open the file (guard-581).
# Windows only, because on Linux /c/... is an ordinary absolute path and no
# shell spells a path with backslashes.

_ON_WINDOWS = os.name == "nt"


def _msys(p: Path) -> str:
    """`C:/x/y` as Git Bash also spells it: `/c/x/y`."""
    s = p.as_posix()
    return "/" + s[0].lower() + s[2:]


def _spell(cmd, kit):
    """A _WIN_ROWS command with the kit spelled three ways: /c/..., C:\\..., C:\\\\...."""
    return cmd.format(msys=_msys(kit), win=str(kit), win2=str(kit).replace("\\", "\\\\"))


_WIN_ROWS = [
    ("msys-path",                  "bash -x {msys}/tools/wait-window.sh",        True),
    ("cd-into-msys",               "cd {msys} && bash -x tools/wait-window.sh",  True),
    ("double-quoted-backslash",    'bash -x "{win}\\tools\\wait-window.sh"',     True),
    ("single-quoted-backslash",    "bash -x '{win}\\tools\\wait-window.sh'",     True),
    ("unquoted-doubled-backslash", "bash -x {win2}\\\\tools\\\\wait-window.sh",  True),
    ("msys-no-loader",             "bash -x {msys}/tools/plain-wait.sh",         False),
    ("cd-into-msys-no-loader",     "cd {msys} && bash -x tools/plain-wait.sh",   False),
    ("quoted-backslash-no-loader", 'bash -x "{win}\\tools\\plain-wait.sh"',      False),
    ("unquoted-doubled-no-loader", "bash -x {win2}\\\\tools\\\\plain-wait.sh",   False),
    ("unquoted-backslash",         "bash -x {win}\\tools\\wait-window.sh",       False),
]


@pytest.mark.skipif(not _ON_WINDOWS, reason="Git Bash path spellings (g-115-15597)")
@pytest.mark.parametrize("cmd,refused", [r[1:] for r in _WIN_ROWS], ids=[r[0] for r in _WIN_ROWS])
def test_windows_spellings_of_a_kit_script(tmp_path, monkeypatch, cmd, refused):
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    command = _spell(cmd, kit)
    got = _off(command, d)
    assert bool(got) is refused, f"{command!r}: expected refused={refused}, got {got}"


@pytest.mark.skipif(not _ON_WINDOWS, reason="Git Bash path spellings (g-115-15597)")
@pytest.mark.parametrize("cmd", [r[1] for r in _WIN_ROWS if r[2]], ids=[r[0] for r in _WIN_ROWS if r[2]])
def test_gate_denies_the_windows_spellings_through_the_real_entry_point(tmp_path, cmd):
    _tree(tmp_path)
    kit = _kit(tmp_path)
    proc = _run_gate(_spell(cmd, kit), env_world=str(tmp_path))
    assert proc.returncode == 0, "a hook must never exit non-zero"
    assert proc.stdout.strip(), f"approved: {cmd!r}"
    hs = json.loads(proc.stdout)["hookSpecificOutput"]
    assert hs["permissionDecision"] == "deny"
    assert "wait-window.sh" in hs["permissionDecisionReason"]


def _other_fixed_drive(path):
    """The root of a fixed local drive other than the one `path` is on, or None."""
    import ctypes
    own = os.path.splitdrive(str(path))[0].upper()
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if letter + ":" != own and ctypes.windll.kernel32.GetDriveTypeW(letter + ":\\") == 3:
            return letter + ":\\"
    return None


@pytest.mark.skipif(not _ON_WINDOWS, reason="Windows drive letters (g-115-15597)")
def test_a_drive_letter_is_read_whatever_drive_the_hook_stands_on(tmp_path, monkeypatch):
    """The token regex stopped at the colon, so `C:/kit/x.sh` was looked up as
    /kit/x.sh on the hook's CURRENT drive: refused only while the hook happened to
    stand on the kit's drive."""
    other = _other_fixed_drive(tmp_path)
    if other is None:
        pytest.skip("needs a second fixed drive")
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    monkeypatch.chdir(other)
    assert _off(f"bash -x {kit.as_posix()}/tools/wait-window.sh", d)
    assert not _off(f"bash -x {kit.as_posix()}/tools/plain-wait.sh", d), "over-refused"


@pytest.mark.skipif(not _ON_WINDOWS, reason="Git Bash path spellings (g-115-15597)")
def test_the_source_walk_reads_an_msys_source_line(tmp_path):
    """A script that reaches the loader only through a helper it sources by its
    /c/... spelling. The walk joined that spelling to the script's directory and
    found nothing."""
    d = _tree(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "helper.sh").write_text(
        '#!/usr/bin/env bash\nsource "$(dirname "${BASH_SOURCE[0]}")/../scripts/_env.sh"\n',
        encoding="utf-8")
    (other / "plain-helper.sh").write_text("#!/usr/bin/env bash\necho hi\n", encoding="utf-8")
    chain = tmp_path / "chain"
    chain.mkdir()
    for name, target in (("drive.sh", (other / "helper.sh").as_posix()),
                         ("msys.sh", _msys(other / "helper.sh")),
                         ("msys-plain.sh", _msys(other / "plain-helper.sh"))):
        (chain / name).write_text(f"#!/usr/bin/env bash\nsource {target}\n", encoding="utf-8")
    assert _off(f"bash -x {chain.as_posix()}/drive.sh", d), "control: the C:/ spelling is walked"
    assert _off(f"bash -x {chain.as_posix()}/msys.sh", d), "the /c/ spelling went unwalked"
    assert not _off(f"bash -x {chain.as_posix()}/msys-plain.sh", d), "over-refused"


# ---- a path may hold spaces () -----------------------------------
#
# Bash opens a quoted path, or one whose spaces are escaped, as one word. The
# token regex stopped at the space and read only what came after it. These rows
# run on every platform.


def _space_kit(tmp: Path):
    """_kit's two scripts, under a directory whose name holds a space."""
    kit = tmp / "kits" / "with space"
    (kit / "tools").mkdir(parents=True)
    (kit / "tools" / "wait-window.sh").write_text(
        '#!/usr/bin/env bash\nsource "$WORLD_PATH/scripts/_env.sh"\nsleep 1\n', encoding="utf-8")
    (kit / "tools" / "plain-wait.sh").write_text(
        "#!/usr/bin/env bash\nsleep 1\n", encoding="utf-8")
    return kit


def _spell_spaced(cmd, kit):
    return cmd.format(kit=kit.as_posix(), esc=kit.as_posix().replace(" ", "\\ "))


_SPACE_ROWS = [
    ("double-quoted",           'bash -x "{kit}/tools/wait-window.sh"',                         True),
    ("single-quoted",           "bash -x '{kit}/tools/wait-window.sh'",                         True),
    ("escaped-space",           "bash -x {esc}/tools/wait-window.sh",                           True),
    ("world-path-var",          'bash -x "$WORLD_PATH/kits/with space/tools/wait-window.sh"',   True),
    ("double-quoted-no-loader", 'bash -x "{kit}/tools/plain-wait.sh"',                          False),
    ("escaped-space-no-loader", "bash -x {esc}/tools/plain-wait.sh",                            False),
]


@pytest.mark.parametrize("cmd,refused", [r[1:] for r in _SPACE_ROWS], ids=[r[0] for r in _SPACE_ROWS])
def test_a_path_with_spaces(tmp_path, monkeypatch, cmd, refused):
    d = _tree(tmp_path)
    kit = _space_kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    command = _spell_spaced(cmd, kit)
    got = _off(command, d)
    assert bool(got) is refused, f"{command!r}: expected refused={refused}, got {got}"


@pytest.mark.parametrize("cmd", [r[1] for r in _SPACE_ROWS if r[2]], ids=[r[0] for r in _SPACE_ROWS if r[2]])
def test_gate_denies_a_path_with_spaces_through_the_real_entry_point(tmp_path, cmd):
    _tree(tmp_path)
    kit = _space_kit(tmp_path)
    proc = _run_gate(_spell_spaced(cmd, kit), env_world=str(tmp_path))
    assert proc.returncode == 0, "a hook must never exit non-zero"
    assert proc.stdout.strip(), f"approved: {cmd!r}"
    hs = json.loads(proc.stdout)["hookSpecificOutput"]
    assert hs["permissionDecision"] == "deny"
    assert "wait-window.sh" in hs["permissionDecisionReason"]


def test_the_source_walk_reads_a_quoted_source_line_with_spaces(tmp_path):
    d = _tree(tmp_path)
    other = tmp_path / "other dir"
    other.mkdir()
    (other / "helper.sh").write_text(
        '#!/usr/bin/env bash\nsource "$(dirname "${BASH_SOURCE[0]}")/../scripts/_env.sh"\n',
        encoding="utf-8")
    (other / "plain-helper.sh").write_text("#!/usr/bin/env bash\necho hi\n", encoding="utf-8")
    chain = tmp_path / "chain"
    chain.mkdir()
    for name, target in (("spaced.sh", other / "helper.sh"),
                         ("spaced-plain.sh", other / "plain-helper.sh")):
        (chain / name).write_text(f'#!/usr/bin/env bash\nsource "{target.as_posix()}"\n',
                                  encoding="utf-8")
    assert _off(f"bash -x {chain.as_posix()}/spaced.sh", d), "a quoted source line went unwalked"
    assert not _off(f"bash -x {chain.as_posix()}/spaced-plain.sh", d), "over-refused"


def test_a_quoted_command_string_is_still_scanned_word_by_word(tmp_path):
    """A quoted span is read whole (), because a quoted path may hold
    spaces; the word scan must still run inside it, so a quoted COMMAND that ends
    in a script name still has that script found. Reading `"bash -x wrapper.sh"`
    only as one path would hide the script inside it."""
    d = _tree(tmp_path)
    for cmd in ('sh -c "bash -x wrapper.sh"', "sh -c 'bash -x wrapper.sh'",
                'bash -xc "true;wrapper.sh"'):
        assert _off(cmd, d), f"a quoted command hid its script: {cmd!r}"


def test_the_new_readings_cost_time_in_proportion_to_the_command():
    """A rejected redesign of 's reader backtracked: 1,000 characters
    of backslash pairs took 3.3 s against 0.2 ms before, and every Bash call that
    could carry a trace runs this gate. A 100,000-character command of each shape
    the new readings take must finish well inside the hook's 15 s budget. The
    slow shape is a long word that holds NO .sh, because a backtracking scan then
    fails from every start; a word that ends in .sh matches at once even there.
    A long run of word characters, where the token regex this module has always
    used was the cost, is pinned by the g-115-15599 tests below."""
    import time
    for text in ("\\a" * 50000, "a:" * 50000, "\\a" * 50000 + ".sh", '"a b.sh" ' * 10000):
        t0 = time.perf_counter()
        pred._script_tokens(text)
        took = time.perf_counter() - t0
        assert took < 2.0, f"{took:.1f} s on {text[:12]!r}..."


def test_credential_scripts_in_cost_time_in_proportion_to_the_word_count():
    """. The whole call, not just _script_tokens: credential_scripts_in
    ran _cd_dirs(command[:start]) per token, re-scanning the whole prefix before
    every .sh word, so its time grew with the SQUARE of the plus-bearing .sh word
    count (measured: main 0.598/2.290/11.172 s at N=2000/4000/8000 '+a.sh' words;
    the cd context is now computed once in a forward pass and binary-searched).
    Doubling N must multiply the time by about 2, not 4, and N=8000 must finish
    under 2 s -- inside the hook's 15 s budget, which fails open on timeout."""
    import time
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        root, dirs = str(d.parent), [str(d)]
        # The plus-bearing shape the measurement used: a word-run reading finds
        # nothing ('+' is outside its class), so each word reaches credential
        # lookup only through the whole-word readings.
        for n in (1000, 2000):
            text = "bash -x " + "+a.sh " * n
            best = min(_time_call(pred.credential_scripts_in, text, root, dirs)
                       for _ in range(3))
            t0 = time.perf_counter()
            pred.credential_scripts_in(text, root, dirs)
            took = time.perf_counter() - t0
            best = min(best, took)
            if n == 1000:
                t_small = best
            else:
                t_big = best
        assert t_big < t_small * 2.6, (
            f"not linear: {t_small:.3f} s at N=1000 vs {t_big:.3f} s at N=2000 "
            f"(ratio {t_big / max(t_small, 1e-6):.1f}; near-4 means quadratic)")
        text = "bash -x " + "+a.sh " * 8000
        took = min(_time_call(pred.credential_scripts_in, text, root, dirs)
                   for _ in range(3))
        assert took < 2.0, f"{took:.3f} s at N=8000 (expected < 2 s)"


def _time_call(fn, text, root, dirs):
    import time
    t0 = time.perf_counter()
    fn(text, root, dirs)
    return time.perf_counter() - t0


# ---- : the token regex runs on words, never on the whole command -----

# Reading 1 of _script_tokens is _SCRIPT_TOKEN, whose cost grows with the cube of a run
# of word characters that holds no .sh. A hook that outlives its 15 s budget only warns,
# so a traced command carrying such a run went through unchecked. The scan now runs on
# each word cut at its last .sh. A wrong windowing fails one of two ways and one test
# pins each: it loses or invents a token (the differential), or it is slow again (the
# timing test, which runs in a child process so a regression fails in 15 s, not never).

_N_RANDOM = 100_000
_PIECES = [
    "a", "b", "x", "kit", ".sh", ".sh", "x.sh", ".", "/", "$", "~", "{", "}", '"', "'", "-",
    ":", "\\", " ", ";", "\n", "_", "sh", ".s", "h", "é", "日", "٣", " ",
    "&", "|", "(", ")", "<", ">", "=", "+", "@", ",", "%", "$(", "$\x7b", "bash -x ",
    "source ", "../", "C:", "\\\\", '\\"', "\\ ",
]


def _real_bash_lines():
    """Every distinct line of shell source in core/scripts, and every Bash: line the
    skills tell the agent to run: real Bash, as this repo writes it."""
    root = CORE_SCRIPTS.parent.parent
    lines = set()
    for path in CORE_SCRIPTS.glob("*.sh"):
        text = path.read_text(encoding="utf-8", errors="replace")
        lines.update(line for line in text.splitlines() if line.strip())
    for path in (root / ".claude" / "skills").glob("*/SKILL.md"):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "Bash:" in line:
                lines.add(line.split("Bash:", 1)[1].strip())
    return sorted(lines)


def test_the_windowed_token_scan_returns_the_pairs_the_whole_command_scan_returns(monkeypatch):
    """THE DIFFERENTIAL (). Reading 1 must return exactly the (offset, token)
    pairs _SCRIPT_TOKEN.finditer(text) returns on the whole text, which is what it did
    before the scan was windowed. Every match ends in .sh and sits inside one word run,
    but an argument is how a boundary case slips by, so 100,000 random strings over the
    characters a path can hold and every distinct line of real Bash in this repo are
    scanned both ways. Readings 2 to 4 call _shell_unquote and reading 5 (_shell_words,
    the quote-aware single pass) builds its tokens without it, so a stand-in for each that
    tags its output leaves reading 1's pairs as the untagged ones."""
    import random
    monkeypatch.setattr(pred, "_shell_unquote", lambda word: "\x00" + word)
    real_words = pred._shell_words
    monkeypatch.setattr(pred, "_shell_words",
                        lambda text: [(start, "\x00" + word) for start, word in real_words(text)])
    tagged = pred._script_tokens("bash -x kit/x.sh")
    assert any(tok.startswith("\x00") for _, tok in tagged), tagged  # control: the others ARE tagged
    assert any(not tok.startswith("\x00") for _, tok in tagged), tagged  # control: reading 1 is not
    spaced = pred._script_tokens('bash -x "a b/x".sh')  # only reading 5 holds the space
    assert any(tok.startswith("\x00") and "a b/x" in tok for _, tok in spaced), spaced  # control: reading 5 IS tagged

    rng = random.Random(15599)
    random_texts = ["".join(rng.choice(_PIECES) for _ in range(rng.randint(0, 16)))
                    for _ in range(_N_RANDOM)]
    real_lines = _real_bash_lines()
    assert len(real_lines) >= 1000, f"only {len(real_lines)} real Bash lines were found"
    matched = 0
    for text in random_texts + real_lines:
        want = {(m.start(), m.group(0).strip("\"'")) for m in pred._SCRIPT_TOKEN.finditer(text)}
        got = {pair for pair in pred._script_tokens(text) if not pair[1].startswith("\x00")}
        assert got == want, f"the windowed scan differs on {text[:200]!r}: {sorted(got)} vs {sorted(want)}"
        matched += bool(want)
    assert matched >= 5000, f"only {matched} inputs held a match, so the differential barely ran"
    print(f"g-115-15599 differential: {len(random_texts)} random strings + {len(real_lines)} "
          f"real Bash lines, {matched} holding a match, 0 differences")


def test_a_long_word_with_a_slash_then_sh_finishes_in_linear_time():
    """. A word holding a long middle-class run before a slash and then
    .sh (e.g. 'a'*40000 + '/b.sh') cost time in the SQUARE of the run's length with
    the regex (40k: 2.0 s, 100k: 12.6 s on Linux 6.8.0). The linear scanner
    _script_token_scan replaces _SCRIPT_TOKEN.finditer in reading 1, and this test
    pins its near-linear timing: 200k characters must finish under 0.5 s. The regex
    is kept for the differential test above, which compares the two on small inputs."""
    import time
    n = 200_000
    word = 'a' * n + '/b.sh'
    t0 = time.perf_counter()
    result = pred._script_token_scan(word)
    took = time.perf_counter() - t0
    assert took < 0.5, f"scanner took {took:.3f} s on {n}+5 characters (expected < 0.5 s)"
    assert result == [(0, n + 5)], f"scanner returned {result[:3]}..., expected [(0, {n+5})]"
    # Also verify _script_tokens (which now calls the scanner) is fast on the same shape
    text = 'bash -x ' + word
    t0 = time.perf_counter()
    pred._script_tokens(text)
    took = time.perf_counter() - t0
    assert took < 1.0, f"_script_tokens took {took:.3f} s on the same shape"


_TIMING_CHILD = r'''
import importlib.util, json, os, sys, time
sys.path.insert(0, os.path.dirname(sys.argv[1]))
spec = importlib.util.spec_from_file_location("pred", sys.argv[1])
pred = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pred)
job = json.loads(sys.stdin.read())
rows = []
for name, run in job["shapes"].items():
    t0 = time.perf_counter()
    alone = pred.offending("bash -x " + run, job["root"], job["dirs"])
    t1 = time.perf_counter()
    beside = pred.offending("echo " + run + " ; bash -x " + job["wrapper"], job["root"], job["dirs"])
    rows.append([name, t1 - t0, bool(alone), time.perf_counter() - t1, bool(beside)])
print(json.dumps(rows))
'''


def test_a_traced_command_holding_a_long_run_of_word_characters_is_still_checked(tmp_path):
    """. A 100,000-character run of word characters with no .sh made the token
    regex cost time in the cube of its length (1,000 characters took 0.6 s on Linux and
    2.6 s on a desktop), so the hook outlived its 15 s budget, and a timed-out hook only
    warns: the command went through whatever script it traced. Each shape must be checked
    in under a second, AND a credential wrapper traced beside the run must still be
    refused. The check runs in a child process with the hook's own budget as its timeout,
    so a regression fails here in 15 s instead of hanging the suite. Not covered: a long
    run, then a slash, then .sh in ONE word, which still costs time in the square of the
    run (the comment above _SCRIPT_TOKEN has the measurement)."""
    d = _tree(tmp_path)
    n = 100_000
    shapes = {
        "letters": "a" * n,
        "hex digits": ("0123456789abcdef" * (n // 16 + 1))[:n],
        "dots": "a." * (n // 2),
        "every path character": ("a/$~{}\"'-." * (n // 10 + 1))[:n],
        "tail after a script name": "x.sh" + "a" * n,
        "empty quotes after a script name": "kit.sh" + '""' * (n // 2),
    }
    job = {"shapes": shapes, "root": str(d.parent), "dirs": [str(d)], "wrapper": f"{d}/wrapper.sh"}
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _TIMING_CHILD, str(CORE_SCRIPTS / "_xtrace_credential_predicate.py")],
            input=json.dumps(job), capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        pytest.fail("the predicate outlived the hook's 15 s budget on a long run of word characters")
    assert proc.returncode == 0, proc.stderr[-800:]
    rows = json.loads(proc.stdout)
    assert len(rows) == len(shapes), rows
    for name, took_alone, alone, took_beside, beside in rows:
        assert took_alone < 1.0, f"{name}: {took_alone:.2f} s to check the run alone"
        assert took_beside < 1.0, f"{name}: {took_beside:.2f} s to check the run beside a traced wrapper"
        assert not alone, f"{name}: refused a run that names no credential script"
        assert beside, f"{name}: a traced credential wrapper beside the run went unrefused"


# ---- : punctuation in an unquoted path, and a quote-split extension --

_PUNCT = {"plus": "+", "at": "@", "comma": ",", "equals": "=", "percent": "%"}


def _punct_kit(tmp: Path, ch: str):
    kit = tmp / "kits" / f"k{ch}1"
    (kit / "tools").mkdir(parents=True)
    (kit / "tools" / "wait-window.sh").write_text(
        '#!/usr/bin/env bash\nsource core/scripts/_paths.sh\n'
        'source "$WORLD_PATH/scripts/_env.sh"; export WORLD_PATH\nsleep 1\n', encoding="utf-8")
    (kit / "tools" / "plain-wait.sh").write_text(
        '#!/usr/bin/env bash\nsleep "${1:-1}"\n', encoding="utf-8")
    return kit


@pytest.mark.parametrize("name", list(_PUNCT), ids=list(_PUNCT))
def test_an_unquoted_path_holding_punctuation_is_read(tmp_path, monkeypatch, name):
    d = _tree(tmp_path)
    kit = _punct_kit(tmp_path, _PUNCT[name])
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    assert _off(f"bash -x {kit.as_posix()}/tools/wait-window.sh", d), name
    assert not _off(f"bash -x {kit.as_posix()}/tools/plain-wait.sh", d), name


_SPLIT = ['wait-window.s"h"', "wait-window.'sh'", 'wait-window."sh"', 'wait-window.s\\h']


@pytest.mark.parametrize("tail", _SPLIT, ids=["dq-tail", "sq-whole", "dq-whole", "backslash"])
def test_a_script_whose_extension_is_split_by_quotes_is_read(tmp_path, monkeypatch, tail):
    d = _tree(tmp_path)
    kit = _kit(tmp_path)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    assert _off(f"bash -x {kit.as_posix()}/tools/{tail}", d), tail
    assert not _off(f"bash -x {kit.as_posix()}/tools/" + tail.replace("wait-window", "plain-wait"), d), tail



# The cut at the last .sh (reading 4): a word that runs on past the extension is cut
# before the lookup. The directory holds a plus, so the word-run reading cannot find
# the script either; only the whole unquoted word cut at its last .sh can ().
_TRAIL = {"colon": ":x", "equals": "=1", "comma": ",x", "plus": "+x", "percent": "%"}


@pytest.mark.parametrize("name", list(_TRAIL), ids=list(_TRAIL))
def test_punctuation_after_the_script_name_is_cut_before_the_lookup(tmp_path, monkeypatch, name):
    d = _tree(tmp_path)
    kit = _punct_kit(tmp_path, "+")
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    assert _off(f"bash -x {kit.as_posix()}/tools/wait-window.sh{_TRAIL[name]}", d), name
    assert not _off(f"bash -x {kit.as_posix()}/tools/plain-wait.sh{_TRAIL[name]}", d), name


# ---- : six spellings of a kit path the reading above still missed ----

def _named_kit(tmp: Path, dirname: str):
    kit = tmp / "kits" / dirname
    (kit / "tools").mkdir(parents=True)
    (kit / "tools" / "x.sh").write_text(
        '#!/usr/bin/env bash\nsource core/scripts/_paths.sh\n'
        'source "$WORLD_PATH/scripts/_env.sh"; export WORLD_PATH\nsleep 1\n', encoding="utf-8")
    (kit / "tools" / "y.sh").write_text('#!/usr/bin/env bash\nsleep 1\n', encoding="utf-8")
    return kit


# (id, kit dir name, command template, {k}=kit dir as posix, {e}=kit dir with the
# characters a shell must escape backslashed). {s} is the script name: x (loader) or y.
_RESIDUE_ROWS = [
    ("brace-empty-relative", "k{}1",     "bash -x kits/k{{}}1/tools/{s}.sh"),
    ("brace-word-relative",  "k{x}1",    "bash -x kits/k{{x}}1/tools/{s}.sh"),
    ("brace-empty-absolute", "k{}1",     "bash -x {k}/tools/{s}.sh"),
    ("escaped-space-plus",   "k a+1",    "bash -x {e}/tools/{s}.sh"),
    ("escaped-meta-plus",    "k;a+1",    "bash -x {e}/tools/{s}.sh"),
    ("quoted-space-split-sh", "k a1",    'bash -x "{k}/tools/{s}".sh'),
    ("ansi-c-extension",     "k1",       "bash -x {k}/tools/{s}$'.sh'"),
    ("ansi-c-hex-extension", "k1",       "bash -x {k}/tools/{s}$'\\x2esh'"),
]


def _residue_cmd(tmpl, kit, s):
    esc = kit.as_posix()
    for ch in (" ", ";"):
        esc = esc.replace(ch, "\\" + ch)
    return tmpl.format(k=kit.as_posix(), e=esc, s=s)


@pytest.mark.parametrize("dirname,tmpl", [r[1:] for r in _RESIDUE_ROWS], ids=[r[0] for r in _RESIDUE_ROWS])
def test_the_six_missed_kit_path_spellings_are_refused_and_their_twins_are_not(tmp_path, monkeypatch, dirname, tmpl):
    d = _tree(tmp_path)
    kit = _named_kit(tmp_path, dirname)
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    loader = _residue_cmd(tmpl, kit, "x")
    twin = _residue_cmd(tmpl, kit, "y")
    assert _off(loader, d), f"missed: {loader!r}"
    assert not _off(twin, d), f"over-refused: {twin!r}"


def test_a_quote_aware_word_scanner_reads_one_word_per_shell_word():
    assert pred._shell_words('bash -x "a b/x".sh ; k\\ 1/y.sh') == [
        (0, "bash"), (5, "-x"), (8, "a b/x.sh"), (21, "k 1/y.sh")]
    assert pred._shell_words("x$'.s\\x68'") == [(0, "x.sh")]
    assert pred._shell_words("'open quote ; stays") == [(0, "open quote ; stays")]


def test_the_word_scanner_costs_time_in_proportion_to_the_command():
    import time
    short, long_ = "bash -x 'a b' " * 200, "bash -x 'a b' " * 4000
    t0 = time.perf_counter(); pred._shell_words(short); a = time.perf_counter() - t0
    t0 = time.perf_counter(); pred._shell_words(long_); b = time.perf_counter() - t0
    assert b < max(a, 0.002) * 60, (a, b)


# ---- the detective -------------------------------------------------------


def test_detective_shares_the_predicate_with_the_gate():
    """A divergence between the layers is worse than either being absent: the
    sweep would report clean over exactly the population the gate stopped
    covering."""
    src = AUDIT.read_text(encoding="utf-8")
    assert "from _xtrace_credential_predicate import offending" in src
    assert "def has_xtrace" not in src, "the detective must not restate the predicate"


def test_detective_exempts_its_own_family():
    audit = _load("xcred_audit", AUDIT)
    for name in ("_xtrace_credential_predicate.py", "xtrace-credential-gate.py",
                 "xtrace-credential-audit.py"):
        assert name in audit.SELF_EXEMPT, (
            "the defense quotes offending shapes on purpose; scanning itself "
            "would report the defense as the defect on every run")


# ---- override logging (regression: the deny message promised it) ---------
#
# The deny text says "The bypass is recorded", and for the gate's first hour it
# was not: no logging existed at all. An unlogged bypass makes a security
# control's own promise false, and the goal's VERIFY BY clause requires the
# override be "allowed AND logged". These tests assert at the DECISION boundary
# with the writer monkeypatched -- whether a record then survives the spool is
# _gate_log's own tested responsibility, not this gate's.

import io  # noqa: E402


def _drive_gate(monkeypatch, command, search_root):
    """Run the gate's main() over one payload, capturing its log calls."""
    spec = importlib.util.spec_from_file_location("xcred_gate", GATE)
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)

    calls = []
    monkeypatch.setattr(gate, "_gate_log_write",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setenv("WORLD_PATH", str(search_root))
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    try:
        gate.main()
    except SystemExit:
        pass
    return calls


def test_a_denied_command_logs_a_block(monkeypatch):
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        calls = _drive_gate(monkeypatch, f"bash -x {d}/wrapper.sh", d.parent)
        decisions = [a[1] for a, _ in calls]
        assert "block" in decisions, f"expected a block firing, got {decisions}"


def test_the_override_bypass_is_logged(monkeypatch):
    """THE regression. Allowed is only half the contract; recorded is the other."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        cmd = f'{pred.OVERRIDE_TOKEN}="auditing the bypass path" bash -x {d}/wrapper.sh'
        calls = _drive_gate(monkeypatch, cmd, d.parent)
        overrides = [(a, k) for a, k in calls if a[1] == "override"]
        assert overrides, f"bypass went unrecorded; decisions={[a[1] for a, _ in calls]}"
        assert overrides[0][1].get("override_reason"), "override needs a reason"
        assert "wrapper.sh" in (overrides[0][1].get("trigger_matched") or ""), (
            "the record must name what WOULD have been blocked")


def test_a_token_on_a_harmless_command_is_not_a_bypass(monkeypatch):
    """It logs the COUNTERFACTUAL, not the token's presence -- otherwise every
    command merely mentioning the token would register as a bypass."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        calls = _drive_gate(monkeypatch, f"echo hi # {pred.OVERRIDE_TOKEN}", d.parent)
        assert not [1 for a, _ in calls if a[1] == "override"]


def test_an_ordinary_command_logs_nothing(monkeypatch):
    """noop is deliberately unlogged: this hook fires on EVERY Bash call."""
    with tempfile.TemporaryDirectory() as t:
        d = _tree(Path(t))
        assert _drive_gate(monkeypatch, "echo hello", d.parent) == []


def test_gate_id_is_registered_in_the_gate_registry():
    """_gate_log.log: 'gate_id MUST match an id in core/config/gates.yaml or the
    retirement evaluator will not see this gate's firings.'"""
    import yaml
    spec = importlib.util.spec_from_file_location("xcred_gate2", GATE)
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    registry = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "gates.yaml").read_text(
        encoding="utf-8"))
    assert gate.GATE_ID in [g["id"] for g in registry["gates"]]


# ---- : shapes the two-cd change let through -----------------------
#
# The close review of  ran these in real bash with a fake loader: each
# prints the secret. The code before that change refused them (the nested ones
# too), the code after it approved them.

import random  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402


def _b_kit(tmp: Path):
    """b/s.sh sources the loader one level up and decoy/s.sh is clean. No other
    s.sh exists, so only the cd context can find the script."""
    (tmp / "_env.sh").write_text("export SECRET_TOKEN=abc\n", encoding="utf-8")
    for name, body in (("b", 'source "$(dirname "${BASH_SOURCE[0]}")/../_env.sh"\necho ran\n'),
                       ("decoy", "echo clean\n")):
        (tmp / name).mkdir()
        (tmp / name / "s.sh").write_text(body, encoding="utf-8")


_LET_THROUGH = [
    # a cd target the hook cannot resolve leaves the earlier directory in place
    ("cd-pwd", 'cd b && cd "$(pwd)" && bash -x s.sh'),
    ("cd-arg1", 'cd b; cd "$1" 2>/dev/null; bash -x s.sh'),
    ("cd-unset", 'cd b && cd "$NOPE"; bash -x s.sh'),
    ("cd-default", 'cd b && cd "${NOPE:-.}" && bash -x s.sh'),
    ("cd-empty", 'cd b && cd "" && bash -x s.sh'),
    ("cd-in-subshell", 'cd b && (cd "$NOPE" 2>/dev/null); bash -x s.sh'),
    ("pushd-popd", 'cd b; pushd "$NOPE" 2>/dev/null; popd 2>/dev/null; bash -x s.sh'),
    ("dirname-idiom", 'cd b && HERE="$(cd "$(dirname "$0")" && pwd)" && bash -x s.sh'),
    # a cd inside quoted text that also holds a substitution is still a cd
    ("bash-c", 'bash -c "true; cd b && echo $(date) && bash -x s.sh"'),
    ("comment-kit", '# the kit\'s setup\ncd b && echo "at $(date)" && echo \'go\' && bash -x s.sh'),
    ("comment-dont", '# don\'t skip this\ncd b\necho "$(date)" \'ok\'\nbash -x s.sh'),
    # a cd written after the script never applies to it
    ("offsets-decoy", 'cd b; echo "$(date) ' + "a" * 46 + '"; bash -x s.sh; cd ../decoy'),
    ("offsets-unset", 'cd b && echo "$(date) release notes for the night run" && bash -x s.sh && cd $NOPE'),
    # inside a substitution, or two quotes deep, the inner cd is still seen
    ("nested-subst", 'x=$(cd "$(cd b && bash -x s.sh)" && pwd)'),
    ("nested-echo", 'echo $(cd "$(cd b && bash -x s.sh)")'),
    ("nested-quoted", 'echo "$(cd "$(cd b && bash -x s.sh)")"'),
]


def _gate_decision(command, root: Path):
    """The real hook entry point, answering for a project rooted at `root`."""
    env = dict(os.environ, PROJECT_ROOT=str(root), WORLD_PATH=str(root))
    proc = subprocess.run([sys.executable, str(GATE)], cwd=str(root), env=env, capture_output=True,
                          text=True, timeout=60,
                          input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}))
    assert proc.returncode == 0, "a hook must never exit non-zero"
    if not proc.stdout.strip():
        return None
    return json.loads(proc.stdout)["hookSpecificOutput"]


@pytest.mark.parametrize("cmd", [r[1] for r in _LET_THROUGH], ids=[r[0] for r in _LET_THROUGH])
def test_a_shape_the_two_cd_change_let_through_is_refused(tmp_path, cmd):
    _b_kit(tmp_path)
    assert _gate_decision("cd b && bash -x s.sh", tmp_path), "control: the plain form is refused"
    got = _gate_decision(cmd, tmp_path)
    assert got and got["permissionDecision"] == "deny", f"approved: {cmd!r}"
    assert "s.sh" in got["permissionDecisionReason"]


def test_a_cd_written_after_the_script_does_not_reach_it(tmp_path):
    """The second reading's offsets are the command's own: its shorter text once
    put a later cd ahead of an earlier script."""
    _b_kit(tmp_path)
    cmd = 'cd decoy; echo "$(date) ' + "a" * 46 + '"; bash -x s.sh; cd ../b'
    assert _gate_decision(cmd, tmp_path) is None


def test_a_cd_in_quoted_words_beside_a_substitution_does_not_hide_the_real_one(tmp_path):
    """Only the second reading refuses this: read as raw text, the quoted cd is the
    latest one and its clean s.sh is found first."""
    _b_kit(tmp_path)
    got = _gate_decision('cd b; echo "then cd ../decoy at $(date)"; bash -x s.sh', tmp_path)
    assert got and got["permissionDecision"] == "deny"


# Fragments fuzzed commands are built from; {t} is a script name of its own.
_CD_FRAGMENTS = (
    "cd a", "cd b", "cd a=b.sh", "pushd c", "popd", "cd ..", "cd -", "cd -- d", "cd /x",
    'cd "$NOPE"', 'cd "$(pwd)"', 'cd "$1"', 'cd ""', "cd 'e f'", "(cd a)",
    'echo "$(date) cd z" \'q\'', "# don't cd g", 'bash -c "cd h && bash -x {t}"',
    'x=$(cd "$(cd i && bash -x {t})" && pwd)', "bash -x {t}", "source k/{t}", "cd {t}", 'cd "q/{t}"',
)
_JOINERS = (" && ", "; ", "\n", " || ", " | ", " ")


def test_every_script_gets_the_directory_list_of_its_own_prefix():
    """The one-pass list must be the one _cd_dirs gives the text before the script,
    over commands with two or more cds, unresolvable targets and quotes included."""
    rng = random.Random(19637)
    tokens = listed = 0
    for _ in range(4000):
        parts = [rng.choice(_CD_FRAGMENTS).replace("{t}", f"t{i}.sh") for i in range(rng.randint(3, 8))]
        cmd = parts[0] + "".join(rng.choice(_JOINERS) + p for p in parts[1:])
        if len(re.findall(r"\b(?:cd|pushd)\s", cmd)) < 2:
            continue
        for start, _path, dirs, _skeleton in pred._token_dirs(cmd, env={}):
            assert dirs == pred._cd_dirs(cmd[:start], env={}), (cmd, start)
            tokens += 1
            listed += bool(dirs)
    assert tokens > 5000 and listed > 3000, (tokens, listed)


@pytest.mark.parametrize("tail", ["bash -x {abs}", "bash -x wrapper.sh"], ids=["absolute", "by-name"])
def test_ten_thousand_cds_are_refused_inside_the_hook_budget(tmp_path, tail):
    d = _tree(tmp_path)
    cmd = "cd a; " * 10_000 + tail.format(abs=(d / "wrapper.sh").as_posix())
    t0 = time.monotonic()
    got = _gate_decision(cmd, tmp_path)
    elapsed = time.monotonic() - t0
    assert elapsed < 15, f"{elapsed:.1f}s is past the hook's budget (hook-registry.json)"
    assert got and got["permissionDecision"] == "deny"


def test_a_check_that_cannot_finish_refuses(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("xcred_gate_budget", GATE)
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    shared = sys.modules["_xtrace_credential_predicate"]
    d = _tree(tmp_path)
    traced = f"bash -x {d.as_posix()}/plain.sh"
    env = {"PROJECT_ROOT": str(tmp_path)}
    calls = []
    monkeypatch.setattr(gate, "_gate_log_write", lambda *a, **k: calls.append((a, k)))
    run = {"tool_name": "Bash", "tool_input": {"command": traced}}
    assert gate.evaluate(run, env) == gate.PASS_RESULT, "control: a clean script is approved"
    monkeypatch.setattr(shared, "CHECK_BUDGET_S", 0)
    with pytest.raises(shared.CheckIncomplete):
        shared.offending(traced, str(tmp_path))
    denied = json.loads(gate.evaluate(run, env)[1])["hookSpecificOutput"]
    assert denied["permissionDecision"] == "deny"
    assert "could not finish" in denied["permissionDecisionReason"]
    assert [a[1] for a, _ in calls] == ["block"]
    untraced = {"tool_name": "Bash", "tool_input": {"command": f"bash {d.as_posix()}/plain.sh"}}
    assert gate.evaluate(untraced, env) == gate.PASS_RESULT, "nothing traced, nothing to check"
    audit_spec = importlib.util.spec_from_file_location("xcred_audit_budget", AUDIT)
    audit = importlib.util.module_from_spec(audit_spec)
    audit_spec.loader.exec_module(audit)
    assert audit._scripts_in(traced, str(tmp_path), []) == ["check-incomplete"], "the detective says so too"
