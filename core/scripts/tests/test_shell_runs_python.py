"""A shell handed a Python source file is refused at the Bash PreToolUse layer (, ).

A shell reads a .py file as a shell script. A module docstring looks to it like a double-quoted word, and it runs every
backtick span and dollar-paren substitution inside that word before the first syntax error stops it. A Body that ran bash on a
module whose docstring held a pathless find -delete deleted a whole Mind checkout (2026-11-12). Pinned here:

  * THE HAZARD IS REAL. Positive control: bash given a synthetic module runs the backtick span of its docstring. Without it the
    refusal would be a rule with no measured premise.
  * THE PREDICATE. shell_runs_python.find refuses every program and option form the class takes (a shell, source, a dot, behind
    an env prefix, a wrapper, a substitution, a heredoc fed to a shell) and approves the right interpreter, a .py that is only
    data or an argument, and a shell with no file operand (the c and s options).
  * THE DENY TEXT. It names py -3, names the .sh wrapper only when one exists, and carries a path holding format characters.
  * THE HOOK. The production entry point denies, logs kind deny-shell-python, honors no override token, and fails open when its
    module is missing or broken.
  * THE NEEDLE. The fourth cheap-exit needle (wrapper and registry) matches every command the predicate flags, in bash's own
    reading and in the dispatcher's port, and leaves the ordinary calls. The wrapper-level rows live in
    test_hook_bash_cheap_exit.py, so a wrapper that leaves early on a deny turns that corpus red.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_registry as hr  # noqa: E402
import shell_runs_python as srp  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

# allow-bare-bash-file: the ["bash", ...] lists below are parser INPUT DATA, never executed; every real shell call here uses BASH

GUARD = SCRIPTS / "bash-store-write-guard.py"
WRAPPER = SCRIPTS / "bash-store-write-guard.sh"
HELPER = SCRIPTS / "_hook_bash_cheap.sh"
REGISTRY = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))

# (command, program the first finding names). Every shape is a command a Body typed or could type; the incident shape and the
# `|| py -3` fallback shape are the ones recorded in the transcripts of one box (39 calls of 137,249, 2026-08 to 2026-11).
DENY = [
    ("bash /srv/acme/core/scripts/acme-tool.py --help", "bash"),
    ('export AGENT_NAME="a"; export ROLE="worker"; bash core/scripts/acme-tool.py --help', "bash"),
    ("sh core/scripts/acme-tool.py", "sh"),
    ("dash core/scripts/acme-tool.py", "dash"),
    ("zsh core/scripts/acme-tool.py", "zsh"),
    ("ksh core/scripts/acme-tool.py", "ksh"),
    ("/bin/bash core/scripts/acme-tool.py", "bash"),
    ("bash.exe core/scripts/acme-tool.py", "bash"),
    ("bash -x core/scripts/acme-tool.py", "bash"),
    ("bash -o pipefail core/scripts/acme-tool.py", "bash"),
    ("bash -euo pipefail core/scripts/acme-tool.py", "bash"),
    ("bash -O extglob core/scripts/acme-tool.py", "bash"),
    ("bash --rcfile rc core/scripts/acme-tool.py", "bash"),
    ("bash -- core/scripts/acme-tool.py", "bash"),
    ("bash core/scripts/ACME-TOOL.PY", "bash"),
    ("source core/scripts/acme-tool.py", "source"),
    (". core/scripts/acme-tool.py", "."),
    ("source\tcore/scripts/acme-tool.py", "source"),
    ("FOO=1 bash core/scripts/acme-tool.py", "bash"),
    ("env FOO=1 bash core/scripts/acme-tool.py", "bash"),
    ("sudo -u nobody bash core/scripts/acme-tool.py", "bash"),
    ("timeout 30 bash core/scripts/acme-tool.py", "bash"),
    ("nohup bash core/scripts/acme-tool.py &", "bash"),
    ("cd core/scripts && bash acme-tool.py", "bash"),
    ('bash "core/scripts/acme-tool.py"', "bash"),
    ("bash 'dir with space/acme-tool.py'", "bash"),
    ('bash "$TOOLS_DIR/acme-tool.py"', "bash"),
    ("bash -c 'bash core/scripts/acme-tool.py'", "bash"),
    ("echo $(bash core/scripts/acme-tool.py)", "bash"),
    ("echo `bash core/scripts/acme-tool.py`", "bash"),
    ("bash <<'EOF'\nbash core/scripts/acme-tool.py\nEOF", "bash"),
    ("bash core/scripts/acme-tool.py | head -5", "bash"),
    ("echo hi\nbash core/scripts/acme-tool.py --help", "bash"),
    ("bash core/scripts/acme-tool.py 2>/dev/null || py -3 core/scripts/acme-tool.py", "bash"),
    ("ssh host 'bash core/scripts/acme-tool.py'", "bash"),
    ("bash\tcore/scripts/acme-tool.py", "bash"),
    ("bash \\\n  core/scripts/acme-tool.py", "bash"),
]

# Commands that mention a .py and a shell word but never hand a shell a Python file.
APPROVE = [
    "py -3 core/scripts/acme-tool.py --help",
    "python3 core/scripts/acme-tool.py",
    "bash core/scripts/acme-tool.sh",
    "bash core/scripts/run-acme.sh core/scripts/tests/test_acme.py",
    "bash -c 'python3 core/scripts/acme-tool.py'",
    "bash -c 'echo hi' core/scripts/acme-tool.py",
    "bash -s core/scripts/acme-tool.py",
    "bash -n core/scripts/acme-tool.sh",
    "cat core/scripts/acme-tool.sh | bash",
    "echo bash core/scripts/acme-tool.py",
    'echo "never run bash core/scripts/acme-tool.py"',
    'git commit -m "docs: never run bash core/scripts/acme-tool.py"',
    "grep -rn 'bash core/scripts/.*\\.py' .claude",
    "cat <<'EOF'\nbash core/scripts/acme-tool.py\nEOF",
    "py -3 - <<'PY'\nprint('bash core/scripts/acme-tool.py')\nPY",
    "ls # bash core/scripts/acme-tool.py",
    "ls core/scripts/*.py",
    "bash core/acme.py/run.sh",
    "bash core/scripts/bash.py.sh",
    "ls",
    "git status",
]


# --------------------------------------------------------------------------- the hazard


@pytest.mark.skipif(sys.platform == "win32", reason="posix shell semantics")
def test_a_shell_runs_the_docstring_span_of_a_module(tmp_path):
    """The premise of the refusal, measured: bash reads the docstring as a double-quoted word and runs its backtick span."""
    marker = tmp_path / "ran"
    module = tmp_path / "acme_mod.py"
    module.write_text('"""Synthetic module.\n\nRun `touch ' + str(marker) + '` first.\n"""\nimport os\n', encoding="utf-8")
    shell = subprocess.run([BASH, str(module)], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert marker.exists(), "bash did not run the docstring span: " + shell.stderr[:200]
    assert shell.returncode != 0, "bash read the module to the end: it stops at the first syntax error"
    marker.unlink()
    py = subprocess.run([sys.executable, str(module)], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert py.returncode == 0 and not marker.exists(), "the right interpreter must not run the span"


# --------------------------------------------------------------------------- the predicate


@pytest.mark.parametrize("command,program", DENY, ids=[f"deny{i:02d}" for i in range(len(DENY))])
def test_find_flags_every_shell_run_on_a_python_file(command, program):
    hits = srp.find(command)
    assert hits, command
    assert hits[0][0] == program, hits
    assert hits[0][1].lower().endswith(".py"), hits


@pytest.mark.parametrize("command", APPROVE, ids=[f"approve{i:02d}" for i in range(len(APPROVE))])
def test_find_leaves_every_command_that_hands_no_shell_a_python_file(command):
    assert srp.find(command) == [], command


@pytest.mark.parametrize("junk", [None, 7, b"bash x.py", "", "bash", 'bash "x.py', "bash 'x.py", "$(", "`", "\x00bash x.py", "bash x.py\n" * 2000])
def test_find_never_raises_and_returns_a_list(junk):
    assert isinstance(srp.find(junk), list)


@pytest.mark.parametrize(
    "words,want",
    [
        (["bash", "x.py"], "x.py"),
        (["bash", "-x", "x.py"], "x.py"),
        (["bash", "+x", "x.py"], "x.py"),
        (["bash", "-o", "pipefail", "x.py"], "x.py"),
        (["bash", "-euo", "pipefail", "x.py"], "x.py"),  # a cluster ending in o takes the next word as its value
        (["bash", "-O", "extglob", "x.py"], "x.py"),
        (["bash", "--rcfile", "rc", "x.py"], "x.py"),
        (["bash", "--norc", "x.py"], "x.py"),
        (["bash", "--", "x.py"], "x.py"),
        (["bash", "--", "-odd.py"], "-odd.py"),  # after -- a leading dash belongs to the file name
        (["/bin/bash", "x.py"], "x.py"),
        (["bash.exe", "x.py"], "x.py"),
        (["source", "x.py"], "x.py"),
        ([".", "x.py"], "x.py"),
        (["bash", "-c", "echo", "x.py"], None),  # x.py is a positional parameter of the string, not a file
        (["bash", "-xc", "echo", "x.py"], None),
        (["bash", "-s", "x.py"], None),  # the program is read from stdin
        (["bash"], None),
        (["bash", "-x"], None),
        (["source"], None),
        (["python3", "x.py"], None),
        (["py", "-3", "x.py"], None),
        ([], None),
    ],
)
def test_operand_is_the_first_argument_that_is_not_an_option(words, want):
    assert srp.operand(words) == want


# --------------------------------------------------------------------------- the deny text


def test_the_refusal_names_the_launcher_and_the_wrapper_only_when_it_exists(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("acme-tool.py", "acme-tool.sh", "solo.py"):
        (scripts / name).write_text("", encoding="utf-8")
    with_wrapper = srp.refusal([("bash", "core/scripts/acme-tool.py")], str(tmp_path))
    assert with_wrapper.startswith("shell run on a Python file refused: bash core/scripts/acme-tool.py.")
    assert "py -3 core/scripts/acme-tool.py" in with_wrapper
    assert "or its wrapper: bash core/scripts/acme-tool.sh" in with_wrapper
    alone = srp.refusal([("bash", "core/scripts/solo.py")], str(tmp_path))
    assert "py -3 core/scripts/solo.py" in alone
    assert "wrapper" not in alone.split("Use instead:")[1].split(". A .py file")[0]
    assert "Nothing in this command ran" in with_wrapper


def test_the_refusal_names_no_wrapper_for_a_path_it_cannot_resolve(tmp_path):
    assert srp.wrapper_for("$TOOLS_DIR/acme-tool.py", str(tmp_path)) is None
    assert srp.wrapper_for("core/scripts/missing.py", str(tmp_path)) is None
    assert srp.wrapper_for("not-python.sh", str(tmp_path)) is None


def test_the_refusal_carries_format_characters_verbatim():
    text = srp.refusal([("bash", "dir/{0}%s{x}.py")], "")
    assert "dir/{0}%s{x}.py" in text  # built by concatenation, never str.format or percent (guard-3803)


# --------------------------------------------------------------------------- the hook


def run_guard(root, command, *, script=GUARD, env_extra=None):
    """The production entry point on a payload. (decision, reason, kind of the last log row)."""
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(root)}
    env = dict(os.environ, PROJECT_ROOT=str(root))
    env.pop("STORE_WRITE_GUARD_OVERRIDE", None)
    env.update(env_extra or {})
    proc = subprocess.run([sys.executable, str(script)], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    log = Path(root) / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl"
    rows = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    kind = json.loads(rows[-1])["kind"] if rows else None
    if not proc.stdout.strip():
        return "allow", "", kind
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    return out["permissionDecision"], out["permissionDecisionReason"], kind


@pytest.mark.parametrize("command,program", DENY, ids=[f"deny{i:02d}" for i in range(len(DENY))])
def test_the_hook_denies_and_logs_every_shell_run_on_a_python_file(tmp_path, command, program):
    decision, reason, kind = run_guard(tmp_path, command)
    assert (decision, kind) == ("deny", "deny-shell-python"), command
    assert reason.startswith("shell run on a Python file refused: "), reason[:80]
    assert "py -3 " in reason


@pytest.mark.parametrize("command", APPROVE, ids=[f"approve{i:02d}" for i in range(len(APPROVE))])
def test_the_hook_approves_the_commands_that_only_mention_one(tmp_path, command):
    decision, _, kind = run_guard(tmp_path, command)
    assert (decision, kind) == ("allow", None), command


def test_the_deny_names_the_wrapper_beside_the_payload_cwd(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "acme-tool.py").write_text("", encoding="utf-8")
    (scripts / "acme-tool.sh").write_text("", encoding="utf-8")
    _, reason, _ = run_guard(tmp_path, "bash core/scripts/acme-tool.py --help")
    assert "or its wrapper: bash core/scripts/acme-tool.sh" in reason


def _stopped_deployment(root):
    """An agents dir with nobody in it: the override's box probe reads NONE_SEEN. A root with no agents dir at all reads
    UNKNOWN and the override is refused before the checks below it run (g-115-15225), which would make these tests vacuous."""
    from _paths import AGENTS_PARENT_DIR

    (Path(root) / AGENTS_PARENT_DIR).mkdir(parents=True, exist_ok=True)


def test_no_override_token_waives_it(tmp_path):
    """The store-write override covers the store write only; a shell has no business running a module with or without it."""
    _stopped_deployment(tmp_path)
    for command in (
        "STORE_WRITE_GUARD_OVERRIDE=x bash core/scripts/acme-tool.py",
        "STORE_WRITE_GUARD_OVERRIDE=x cp snap.jsonl world/guardrails.jsonl; bash core/scripts/acme-tool.py",
    ):
        decision, reason, kind = run_guard(tmp_path, command)
        assert (decision, kind) == ("deny", "deny-shell-python"), command
        assert "STORE_WRITE_GUARD_OVERRIDE" not in reason


def test_the_override_still_passes_a_plain_store_restore(tmp_path):
    _stopped_deployment(tmp_path)
    decision, _, kind = run_guard(tmp_path, "STORE_WRITE_GUARD_OVERRIDE=x cp snap.jsonl world/guardrails.jsonl")
    assert (decision, kind) == ("allow", "override")


def _staged_guard(tmp_path, module_body):
    """The guard staged in a tmp tree beside only its own helpers, with shell_runs_python replaced by module_body."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("bash-store-write-guard.py", "hook_helpers.py", "_stdio.py"):
        shutil.copy(SCRIPTS / name, scripts / name)
    if module_body is not None:
        (scripts / "shell_runs_python.py").write_text(module_body, encoding="utf-8")
    return scripts / "bash-store-write-guard.py"


@pytest.mark.parametrize(
    "module_body",
    [
        None,  # the module is absent
        "raise RuntimeError('import fault')\n",
        "def find(command):\n    raise RuntimeError('parse fault')\n\ndef refusal(hits, cwd=''):\n    return 'x'\n",
        "def find(command):\n    return [('bash', 'x.py')]\n\ndef refusal(hits, cwd=''):\n    raise RuntimeError('text fault')\n",
    ],
    ids=["absent", "import-fault", "find-fault", "refusal-fault"],
)
def test_a_missing_or_broken_module_approves(tmp_path, module_body):
    """A broken gate is recoverable; a fail-closed one stalls every Body, so every internal fault approves."""
    staged = _staged_guard(tmp_path, module_body)
    root = tmp_path / "root"
    root.mkdir()
    decision, _, kind = run_guard(root, "bash core/scripts/acme-tool.py", script=staged)
    assert (decision, kind) == ("allow", None)


def test_a_broken_module_does_not_disable_the_destructive_check(tmp_path):
    """The two checks fail open one by one: a fault in this module must not skip the check that runs after it."""
    staged = _staged_guard(tmp_path, "raise RuntimeError('import fault')\n")
    root = tmp_path / "root"
    kept = root / "agents" / "alpha" / "session" / "x"
    kept.parent.mkdir(parents=True)
    kept.write_text("x", encoding="utf-8")
    env = {"PYTHONPATH": str(SCRIPTS), "MIND_AGENT": "alpha"}  # destructive_op_gate and its helpers come from the real tree
    decision, _, kind = run_guard(root, "rm -rf agents/alpha", script=staged, env_extra=env)
    assert (decision, kind) == ("deny", "deny-destructive")
    assert kept.exists()


def test_find_fails_open_when_the_parser_raises(monkeypatch):
    import destructive_op_gate as dog

    def boom(*args, **kwargs):
        raise RuntimeError("parser fault")

    assert srp.find("bash core/scripts/acme-tool.py"), "control: the real parser flags this command"
    monkeypatch.setattr(dog, "_walk", boom)
    assert srp.find("bash core/scripts/acme-tool.py") == []


# --------------------------------------------------------------------------- the needle


def _payload(command):
    """The real envelope: transcript_path ends in .jsonl and permission_mode is a word ( unit 10)."""
    envelope = {"session_id": "s", "transcript_path": "/srv/acme-mind/.claude/projects/p/abc.jsonl", "cwd": "/srv/acme-mind",
                "permission_mode": "default", "hook_event_name": "PreToolUse", "tool_name": "Bash"}
    return json.dumps({**envelope, "tool_input": {"command": command}, "tool_use_id": "toolu_1"}, ensure_ascii=False).encode()


def _needle():
    """The wrapper's fourth needle, read from the wrapper itself (the one that names source)."""
    src = WRAPPER.read_text(encoding="utf-8")
    found = [n for n in re.findall(r"^\s+'([^']+)'(?: \\|;)", src, re.M) if "source" in n]
    assert len(found) == 1, found
    return found[0]


def _bash_stays(needle, payloads):
    """True per payload when bash's own helper does NOT leave (the needle matched), read through the real hook_bash_cannot_fire."""
    # the needle comes from a file, not argv: Git Bash on Windows rewrites backslashes in a command-line argument
    script = f'source "{HELPER.as_posix()}"; IFS= read -r needle < "$1"; if hook_bash_cannot_fire "$needle"; then echo LEFT; else echo STAY; fi'
    out = []
    with tempfile.TemporaryDirectory() as d:
        needle_file = Path(d) / "needle"
        needle_file.write_bytes(needle.encode("utf-8") + b"\n")
        for p in payloads:
            r = subprocess.run([BASH, "-c", script, "probe", needle_file.as_posix()], input=p, capture_output=True, timeout=60)
            out.append(r.stdout.decode().split()[0] == "STAY")
    return out


def test_the_registry_carries_the_wrappers_needle():
    entry = [h for b in REGISTRY["hooks"]["PreToolUse"] if b["matcher"] == "Bash" for h in b["hooks"] if h["command"].endswith("bash-store-write-guard.sh")]
    assert len(entry) == 1
    assert _needle() in entry[0]["needles"]


def test_the_port_reads_the_needle():
    assert hr.compile_needles([_needle()]) is not None


def test_the_needle_matches_every_command_the_predicate_flags():
    needle = _needle()
    for command, _ in DENY:
        assert srp.find(command), command
        assert hr.can_fire({"needles": [needle]}, _payload(command)) is True, f"the dispatcher would leave out the guard on {command!r}"


def test_bash_reads_the_needle_as_the_port_does_over_the_flagged_commands_and_the_ordinary_ones():
    needle = _needle()
    flagged = [c for c, _ in DENY]
    ordinary = ["ls -la", "git status", "py -3 core/scripts/acme-tool.py --help", "python3 core/scripts/acme-tool.py", "bash core/scripts/acme-tool.sh --x", "echo done"]
    payloads = [_payload(c) for c in flagged + ordinary]
    want = [True] * len(flagged) + [False] * len(ordinary)
    port = [hr.can_fire({"needles": [needle]}, p) for p in payloads]
    assert port == want, [(c, g) for c, g, w in zip(flagged + ordinary, port, want) if g != w]
    assert _bash_stays(needle, payloads) == want


def test_the_needle_leaves_an_ordinary_envelope_and_names_no_word_of_its_own():
    """The envelope carries a .jsonl path and a permission_mode: neither may keep an approve call from leaving."""
    needle = _needle()
    assert hr.can_fire({"needles": [needle]}, _payload("ls -la")) is False
    assert hr.can_fire({"needles": [needle]}, _payload("bash")) is False  # a shell word alone names no file
    assert hr.can_fire({"needles": [needle]}, _payload("bash.py")) is False  # a file called bash.py is not a shell
    assert hr.can_fire({"needles": [needle]}, _payload("x.py")) is False  # a .py alone names no shell
