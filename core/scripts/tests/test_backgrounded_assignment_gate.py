"""Tests for the backgrounded-assignment advisory gate (, guard-7490).

guard-1451: structural/source-text assertions are NEVER sufficient for a wired gate.
Every fire/silent case below is BEHAVIORAL -- it spawns the real gate as a subprocess,
feeds it a real PreToolUse payload on stdin, and asserts on the actual output. The
predicate unit tests are a supplement, not the evidence.

Every SILENT shape is paired with a TWIN that differs in exactly one property and must
FIRE. A silence that holds for an unrelated reason (an early exit, a mis-parse) is
indistinguishable from a working silence without its twin (guard-3134).

guard-3803: the advisory branch asserts the emitted PAYLOAD, not just the predicate; the
text carries literal braces (`${S:?}`), and a bug while composing it would otherwise
degrade the advisory to silence under the gate's fail-open.
guard-1742: the wrapper cases run in the invocation environment the harness provides --
no MIND_AGENT, no WORLD_* -- and through the absolute-path branch of the wrapper that
production uses.
guard-1943: the last test asserts the gate is registered on the Bash matcher.

Hook contract (hook_helpers): silent = exit 0 + EMPTY stdout; advisory = exit 0 + JSON on
stdout with permissionDecision "allow" (the command runs) and the message in
additionalContext, permissionDecisionReason and systemMessage.
"""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
GATE = SCRIPTS / "backgrounded-assignment-gate.py"
WRAPPER = SCRIPTS / "backgrounded-assignment-gate.sh"
SETTINGS = PROJECT_ROOT / ".claude" / "settings.json"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402
import _backgrounded_assignment_predicate as P  # noqa: E402
import hook_registry  # noqa: E402

# Framework env the gate's resolution could depend on. Scrubbed by default so a result
# never depends on which box ran the test (the env axis, guard-1515).
_FRAMEWORK_ENV_PREFIXES = ("MIND_", "WORLD_", "META_", "STORAGE_", "ENVIRONMENT_", "BODY_")

# guard-7490's own example, verbatim.
GUARD_EXAMPLE = "cd X && S=dir && ( job ) & cmd > $S/out"
# The  shape: `export A && S=... && ( subj ) & ( mech ) & wait`.
G37676 = "export A && S=/tmp/d && ( subj > $S/pre-subj.json ) & ( mech > $S/pre-mech.json ) & wait"
# The negative control: the same job layout with the variable set in its own statement
# and every use written as "${S:?}".
CONTROL = 'S=/tmp/d; ( subj > "${S:?}/a" ) & ( mech > "${S:?}/b" ) & wait'

# Shapes recorded on goal  (agent, date) rebuilt from their descriptions, with
# job names genericised. Each must fire; together they are the recall evidence.
INCIDENTS = [
    ("2026-09-28 cd + assign + job, redirect after", "cd X && S=dir && ( job ) & cmd > $S/f"),
    ("2026-10-13 cd + set -u + mkdir, groups on later lines",
     "cd X && set -u && S=dir && mkdir -p $S && ( job1 > $S/a.out ) &\n"
     "( job2 > $S/b.out ) &\n( job3 > $S/c.out ) &\nwait"),
    ("2026-10-17 byte count read back through the same wrong path",
     '/bin/true && S=/tmp/x && ( check1 > "$S/a.out"; echo "bytes=$(wc -c < $S/a.out)" ) &\n'
     '( check2 > "$S/b.out" 2> "$S/b.err" ) &\nwait'),
    ("2026-10-21 retrieval pair", "S=/tmp/x && ( retrieve --a > $S/a ) & ( retrieve --b > $S/b ) & wait"),
    ("2026-10-21 source + census group, read after",
     'cd X && S=/tmp/x && source _paths.sh && ( census > "$S/c.out" 2> "$S/c.err"; echo $? > "$S/c.rc" ) &\n'
     'cat "$S/c.rc"'),
    ("2026-10-23 three groups on separate lines",
     "D=/tmp/x && ( cmd > $D/a ) &\n( cmd > $D/b ) &\n( cmd > $D/c ) &\nwait"),
    ("2026-10-25 two-letter variable", "SC=/tmp/x && ( run --a > $SC/a.json ) & ( run --b > $SC/b.json ) & wait"),
    ("2026-10-26 retrieval pair, command substitution value",
     "S=$(mktemp -d) && ( retrieve --a > $S/a.json ) & ( retrieve --b > $S/b.json ) & wait"),
    ("corpus: read after a backgrounded nohup",
     "P=/tmp/x/p && ROOT=$(git rev-list --max-parents=0 abc | tail -1) && nohup py -3 check.py "
     '--base "$ROOT" > $P/replay.json 2> $P/replay.err < /dev/null &\n'
     'sleep 2; echo "started pid $!"; ls -l $P/replay.json'),
    ("corpus: four groups, results read after the wait",
     'U=/tmp/x/p && echo start && (a > $U/a.out 2> $U/a.err; echo "rc=$?" > $U/a.rc) & '
     '(b > $U/b.out 2> $U/b.err; echo "rc=$?" > $U/b.rc) & wait; cat $U/a.rc $U/b.rc'),
]


def _env(**overrides):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"}
    env.update(overrides)
    return env


def run_gate(command, tool_name="Bash", payload=None, **env):
    """Invoke the gate as the harness does: PreToolUse JSON on stdin (). Returns (rc, stdout)."""
    if payload is None:
        payload = json.dumps({"tool_name": tool_name, "tool_input": {"command": command}})
    proc = subprocess.run([sys.executable, str(GATE)], input=payload,
                          capture_output=True, text=True, timeout=30, env=_env(**env))
    return proc.returncode, proc.stdout


def assert_advisory(command, **env):
    rc, out = run_gate(command, **env)
    assert rc == 0, f"gate must always exit 0; got {rc}"
    assert out.strip(), f"expected an advisory payload, got empty stdout for: {command!r}"
    payload = json.loads(out)
    hso = payload["hookSpecificOutput"]
    assert hso["permissionDecision"] == "allow", f"advisory must never block: {hso}"
    message = hso["additionalContext"]
    assert message and message == hso["permissionDecisionReason"] == payload["systemMessage"]
    return message


def assert_silent(command, tool_name="Bash", **env):
    rc, out = run_gate(command, tool_name=tool_name, **env)
    assert rc == 0, f"gate must always exit 0; got {rc}"
    assert out.strip() == "", f"expected silence (empty stdout), got: {out[:400]}"


# ---------------------------------------------------- the two controls the goal names

def test_guard_example_fires():
    """Outcome 1: guard-7490's own example command."""
    assert_advisory(GUARD_EXAMPLE)


def test_g37676_shape_fires():
    """Outcome 1: the  shape, where the second subshell wrote at /."""
    assert_advisory(G37676)


def test_variable_set_in_its_own_statement_is_silent():
    """Outcome 2: the guard's DO. Firing here would train readers past the advisory."""
    assert_silent(CONTROL)


@pytest.mark.parametrize("label,command", INCIDENTS, ids=[i[0] for i in INCIDENTS])
def test_recorded_incident_shapes_fire(label, command):
    assert_advisory(command)


# ------------------------------------------------------------- the advisory content

def test_advisory_names_the_guard_the_variable_and_the_do():
    message = assert_advisory(GUARD_EXAMPLE)
    assert "guard-7490" in message
    assert "`S`" in message and "S=dir" in message and "$S/out" in message, "must echo what it saw"
    assert "own statement" in message, "the fix"
    assert '"${S:?}"' in message, "the abort-on-unset form"
    assert "BLOCKED" not in message.upper(), "advisory, not a refusal"


def test_advisory_survives_composition_with_literal_braces():
    """guard-3803: the DO line carries `${NAME:?}`; a formatter raises on the brace,
    the fail-open swallows it, and the advisory ships as silence."""
    message = assert_advisory("LONGER_NAME=/tmp/x && ( a ) & ls $LONGER_NAME")
    assert '"${LONGER_NAME:?}/a"' in message


def test_finding_carries_what_the_advisory_needs():
    finding = P.find_violation(GUARD_EXAMPLE)
    assert finding == {"name": "S", "assignment": "S=dir", "reference": "$S/out", "guard": "guard-7490"}


def test_long_tokens_are_truncated_in_the_advisory():
    command = "S=" + "a" * 500 + " && ( job ) & ls $S/" + "b" * 500
    message = assert_advisory(command)
    assert len(message) < 1500, len(message)


# ------------------------------------------------------ one-property twin pairs

# (label, silent command, firing twin). The twin flips exactly the property the label
# names; every other character of the pair is shared.
TWINS = [
    ("own statement vs inside the list",
     "S=d; ( a > $S/a ) & ( b > $S/b ) & wait",
     "S=d && ( a > $S/a ) & ( b > $S/b ) & wait"),
    ("newline vs && continuation",
     "S=d\n( a > $S/a ) & ( b > $S/b ) & wait",
     "S=d &&\n( a > $S/a ) & ( b > $S/b ) & wait"),
    ("no reference after the &",
     "S=d && ( a > $S/a ) & wait",
     "S=d && ( a > $S/a ) & ( b > $S/b ) & wait"),
    ("list not backgrounded",
     "S=d && ( a > $S/a ) && ( b > $S/b ) && wait",
     "S=d && ( a > $S/a ) & ( b > $S/b ) & wait"),
    ("each group assigns its own",
     "S=d && ( a > $S/a ) & S=e && ( b > $S/b ) & wait",
     "S=d && ( a > $S/a ) & ( b > $S/b ) & wait"),
    ("re-assigned in the foreground afterwards",
     "S=d && ( a ) & S=e; ls $S",
     "S=d && ( a ) & S=e && ( b ) & ls $S"),
    ("assigned in the foreground before",
     "S=d; S=e && ( a ) & ls $S",
     "S=e && ( a ) & ls $S"),
    ("brace group keeps the list foreground",
     "S=d && { ( a > $S/a ) & ( b > $S/b ) & wait; }",
     "S=d && ( a > $S/a ) & ( b > $S/b ) & wait"),
    ("prefix assignment is not persisted either way",
     "S=d cmd1 && ( a ) & ls $S",
     "S=d && ( a ) & ls $S"),
    ("& inside the group, not after it",
     "S=d && ( a > $S/a & ) ; ls $S",
     "S=d && ( a > $S/a ) & ls $S"),
    ("single-quoted reference is literal text",
     "S=d && ( a ) & echo '$S'",
     "S=d && ( a ) & echo \"$S\""),
    ("comment holds the &",
     "S=d && ( a ) # setup & run\nls $S",
     "S=d && ( a ) & # setup\nls $S"),
    ("whole-line comment",
     "# " + GUARD_EXAMPLE,
     GUARD_EXAMPLE),
    ("single-quoted lone &",
     "S=d && tr '&' ' ' < f > $S/out",
     "S=d && tr & ' ' < f > $S/out"),
    ("double-quoted lone &",
     'S=d && tr "&" " " < f > $S/out',
     "S=d && tr & ' ' < f > $S/out"),
    ("different variable after the &",
     "S=d && ( a ) & ls $T",
     "S=d && ( a ) & ls $S"),
    ("variable name is a prefix of the other",
     "S=d && ( a ) & ls $SS",
     "S=d && ( a ) & ls ${S}x"),
    # The silent side of each carries a real trailing `&` so the cheap prefilter lets the
    # parser run: with no lone `&` at all, a mis-read `>&` would never be reached.
    ("2>&1 is not a background",
     "S=d && job 2>&1 | tee $S/log && ( other ) &",
     "S=d && job 2>&1 | tee $S/log && ( other ) & ls $S"),
    ("&> is not a background",
     "S=d && job &> $S/log && ( other ) &",
     "S=d && job &> $S/log && ( other ) & ls $S"),
    ("pipeline stage assignment is subshell-local anyway",
     "echo x | S=d && ( a ) & ls $S",
     "echo x && S=d && ( a ) & ls $S"),
    ("quoted in a commit message",
     "git commit -m " + shlex.quote(GUARD_EXAMPLE),
     GUARD_EXAMPLE),
    ("quoted in an echo",
     "echo " + shlex.quote(GUARD_EXAMPLE) + " > notes.md",
     GUARD_EXAMPLE),
    ("heredoc note",
     "cat > notes.md <<'EOF'\n" + GUARD_EXAMPLE + "\nEOF",
     GUARD_EXAMPLE),
    ("export form assigns too",
     "export S; ( a ) & ls $S",
     "export S=d && ( a ) & ls $S"),
    ("declare flags are skipped",
     "declare -x S=d; ( a ) & ls $S",
     "declare -x S=d && ( a ) & ls $S"),
    ("a leading keyword does not hide the assignment",
     "for f in a b; do S=d; ( a ) & done; ls $S",
     "for f in a b; do S=d && ( a ) & done; ls $S"),
    ("no assignment word",
     "cd X && ( a ) & ls $S",
     "cd X && S=d && ( a ) & ls $S"),
]


@pytest.mark.parametrize("label,silent,fires", TWINS, ids=[t[0] for t in TWINS])
def test_one_property_twins(label, silent, fires):
    assert_silent(silent)
    assert_advisory(fires)


@pytest.mark.parametrize("command", [
    "S=d && ( a ) & echo ${#S}",
    "S=d && ( a ) & [ $# -gt 0 ] && ls $S",
    "S=d && ( a ) & echo a#b $S",
])
def test_a_hash_that_starts_no_comment_does_not_hide_the_reference(command):
    """The comment blanker keys on a `#` that begins a word; `${#S}`, `$#` and `a#b` do not."""
    assert_advisory(command)


# ------------------------------------------------- shapes that must never fire

SILENT_SHAPES = [
    ("plain command", "ls -la /tmp"),
    ("empty-ish", "   "),
    ("assignment, no ampersand", "S=dir && ls $S"),
    ("ampersand, no assignment", "( a ) & ( b ) & wait"),
    ("background job without a variable", "nohup job > out.log 2>&1 &"),
    ("assignment backgrounded, nothing reads it", "S=dir && ( job > out.log ) & wait"),
    ("case pattern ends the analysis", 'case "$x" in a) S=1 ;; esac; ( j ) & ls $S'),
    ("unbalanced quote is unparseable", "S=d && ( a ) & echo 'unterminated $S"),
    ("variable assigned and read in one backgrounded list", "S=d && ( a > $S/a ) && ls $S &"),
    ("loop assigns in the foreground", "for f in a b; do ( job $f ) & done; wait; ls $f"),
    ("process substitution", "diff <(a) <(b) & wait"),
    ("assignment inside a command substitution", "x=$(S=d && ( a ) & ls $S) ; ls"),
]


@pytest.mark.parametrize("label,command", SILENT_SHAPES, ids=[s[0] for s in SILENT_SHAPES])
def test_silent_shapes(label, command):
    assert_silent(command)


def test_non_bash_tool_is_silent():
    assert_silent(GUARD_EXAMPLE, tool_name="Read")


# ----------------------------------------------------------------- fail-open

@pytest.mark.parametrize("raw", [
    "not json at all",
    "",
    "[]",
    "null",
    json.dumps({"tool_name": "Bash"}),
    json.dumps({"tool_name": "Bash", "tool_input": "a string"}),
    json.dumps({"tool_name": "Bash", "tool_input": {"command": None}}),
    json.dumps({"tool_name": "Bash", "tool_input": {"command": 7}}),
])
def test_malformed_payloads_fail_open(raw):
    rc, out = run_gate(None, payload=raw)
    assert rc == 0 and out.strip() == ""


def test_predicate_never_raises_on_odd_input():
    for command in (None, 7, "", "&", "$", "=", "&&&&", "S=", "S= && ( a ) & ls $S",
                    "( ( (", ") ) )", "{ { {", "} } }", "S=d && ( a ) & ls ${", "S=d && ( a ) & ls ${S",
                    "\x00\x00", "S=d &\n&\n&\n", "S=d \\\n&& ( a ) &\\\nls $S",
                    "'", '"', "#", "a #", "\\", "'&'", "S=d && ( a ) & ls '$S", 'S=d && ( a ) & ls "$S',
                    "S=d && ( a ) & ls $S # tail", "# only a comment & $S="):
        P.find_violation(command)


def test_deeply_nested_groups_do_not_blow_up():
    P.find_violation("S=d && " + "( " * 500 + "a" + " )" * 500 + " & ls $S")
    P.find_violation("S=d && ( a ) & " + "ls $S && " * 2000 + "true")


# ------------------------------------------------------- the premise, in real bash

def test_premise_the_second_group_sees_no_assignment():
    """The advisory claims the later group runs with the variable unset. Prove it in
    the shell, with no file written: print the value instead of redirecting through it."""
    broken = subprocess.run(
        [BASH, "-c", 'U=/premise-dir && ( echo "g1=[$U]" ) & ( echo "g2=[$U]" ) & wait; echo "parent=[$U]"'],
        capture_output=True, text=True, timeout=30, env=_env())
    lines = set(broken.stdout.split())
    assert "g2=[]" in lines and "parent=[]" in lines, broken.stdout
    fixed = subprocess.run(
        [BASH, "-c", 'U=/premise-dir; ( echo "g1=[$U]" ) & ( echo "g2=[$U]" ) & wait; echo "parent=[$U]"'],
        capture_output=True, text=True, timeout=30, env=_env())
    lines = set(fixed.stdout.split())
    assert {"g1=[/premise-dir]", "g2=[/premise-dir]", "parent=[/premise-dir]"} <= lines, fixed.stdout


def test_premise_the_guarded_form_aborts_instead_of_resolving_to_root():
    proc = subprocess.run(
        [BASH, "-c", 'U=/premise-dir && ( echo ok ) & ( : "${U:?must be set}"; echo reached ) & wait'],
        capture_output=True, text=True, timeout=30, env=_env())
    assert "reached" not in proc.stdout and "must be set" in proc.stderr, (proc.stdout, proc.stderr)


# ------------------------------------------ WRAPPER, invocation environment

def _to_bash_path(p):
    s = str(p).replace("\\", "/")
    return "/" + s[0].lower() + s[2:] if len(s) >= 2 and s[1] == ":" else s


def run_wrapper(command):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    return subprocess.run([BASH, _to_bash_path(WRAPPER)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=60, env=_env())


def test_wrapper_advises_in_the_harness_environment():
    """No MIND_AGENT and no WORLD_* (the harness injects neither into a hook), run by
    absolute path as $CLAUDE_PROJECT_DIR does. A gate that passed only with a hand-run
    environment would hand-test green and never fire (guard-1742)."""
    proc = run_wrapper(G37676)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "guard-7490" in payload["hookSpecificOutput"]["additionalContext"]
    assert payload["systemMessage"]
    sentinel = PROJECT_ROOT / "core" / "logs" / "hook-fires" / "backgrounded-assignment-gate"
    assert sentinel.exists(), "hook-fire sentinel not written"


def test_wrapper_is_silent_on_the_negative_control():
    proc = run_wrapper(CONTROL)
    assert proc.returncode == 0 and proc.stdout.strip() == "" and proc.stderr.strip() == ""


def test_wrapper_exits_zero_whatever_the_gate_does():
    proc = subprocess.run([BASH, _to_bash_path(WRAPPER)], input="not json",
                          capture_output=True, text=True, timeout=60, env=_env())
    assert proc.returncode == 0 and proc.stdout.strip() == ""


# ----------------------------------------------------------- WIRING (guard-1943)

def test_gate_is_wired_on_the_bash_matcher():
    """A gate that is not registered never runs, and every other test here would still
    pass. Assert the registration itself."""
    settings = hook_registry.effective_settings(json.loads(SETTINGS.read_text(encoding="utf-8")))
    commands = []
    for entry in settings.get("hooks", {}).get("PreToolUse", []):
        if "Bash" not in str(entry.get("matcher", "")):
            continue
        for hook in entry.get("hooks", []):
            commands.append(hook.get("command", ""))
    wired = [c for c in commands if "backgrounded-assignment-gate.sh" in c]
    assert len(wired) == 1, (
        "backgrounded-assignment-gate.sh must be registered exactly once on the "
        f"PreToolUse[Bash] matcher; registered commands: {commands}"
    )
