"""Tests for the leading-wildcard grep gate (, guard-7453).

guard-1451: structural/source-text assertions are NEVER sufficient for a wired
gate. Every deny/approve case below is BEHAVIORAL -- it spawns the real gate as a
subprocess, feeds it a real PreToolUse payload on stdin, and asserts on the actual
decision. The predicate unit tests are a supplement, not the evidence.

Every ALLOWED shape is paired with a TWIN that differs in exactly one property and
must be REFUSED. An allow that passes for an unrelated reason (an early exit, a
mis-parse) is indistinguishable from a working allow without its twin.

guard-3803: the deny branch asserts the emitted PAYLOAD, not just the predicate; a
bug while composing the refusal would otherwise degrade it to an approval.
guard-1742: the wrapper cases run in the invocation environment the harness
provides -- no MIND_AGENT, no WORLD_* -- and through the absolute-path branch of
the wrapper that production uses.
guard-1943: the last test asserts the gate is registered on the Bash matcher.

Hook contract (hook_helpers): approve = exit 0 + EMPTY stdout; deny = exit 0 + JSON
on stdout carrying permissionDecision "deny".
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
GATE = SCRIPTS / "leading-wildcard-grep-gate.py"
WRAPPER = SCRIPTS / "leading-wildcard-grep-gate.sh"
SETTINGS = PROJECT_ROOT / ".claude" / "settings.json"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402
import _leading_wildcard_grep_predicate as P  # noqa: E402
import hook_registry  # noqa: E402

# Framework env the gate's resolution could depend on. Scrubbed by default so a
# result never depends on which box ran the test (the env axis, guard-1515).
_FRAMEWORK_ENV_PREFIXES = ("MIND_", "WORLD_", "META_", "STORAGE_", "ENVIRONMENT_", "BODY_")

LITERAL = "g-000-0001"
STORE = '"$WORLD_PATH/aspirations.jsonl"'
# The 2026-09-27T15:38:34Z command, verbatim in structure (BRE, double-quoted
# pattern, leading AND trailing bounded wildcard, store named through $WORLD_PATH).
FOUNDING = 'grep -o ".\\{0,260\\}' + LITERAL + '.\\{0,60\\}" ' + STORE
# Its positive control: anchored on the literal, trailing context only.
CONTROL = 'grep -o "' + LITERAL + '.\\{0,60\\}" ' + STORE


def _env(**overrides):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"}
    env.update(overrides)
    return env


def run_gate(command, tool_name="Bash", **env):
    """Invoke the gate exactly as Claude Code does. Returns (rc, stdout)."""
    payload = {"tool_name": tool_name, "tool_input": {"command": command}}
    proc = subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=30, env=_env(**env))
    return proc.returncode, proc.stdout


def assert_denied(command, **env):
    rc, out = run_gate(command, **env)
    assert rc == 0, f"gate must always exit 0; got {rc}"
    assert out.strip(), f"expected a deny payload, got empty stdout for: {command}"
    hso = json.loads(out)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny", hso
    return hso["permissionDecisionReason"]


def assert_approved(command, tool_name="Bash", **env):
    rc, out = run_gate(command, tool_name=tool_name, **env)
    assert rc == 0, f"gate must always exit 0; got {rc}"
    assert out.strip() == "", f"expected approve (empty stdout), got: {out[:400]}"


# ------------------------------------------------------- the founding incident

def test_founding_incident_shape_is_denied():
    """The exact shape that orphaned a grep and wedged every store write."""
    assert_denied(FOUNDING)


def test_trailing_context_positive_control_is_approved():
    """The same scan anchored on the literal is the CORRECT form and must pass.
    Denying it would train readers past the gate."""
    assert_approved(CONTROL)


def test_deny_reason_names_guard_and_all_three_alternatives():
    reason = assert_denied(FOUNDING)
    assert "guard-7453" in reason
    assert "-obF" in reason and "tail -c +<offset>" in reason, "byte-offset alternative"
    assert "<literal>.\\{0,60\\}" in reason, "trailing-context-only alternative"
    assert "--description-contains" in reason, "store-reader alternative"
    assert "$WORLD_PATH/aspirations.jsonl" in reason, "must echo the target it refused"


def test_deny_reason_survives_composition_with_literal_braces():
    """guard-3803: the message quotes `.{0,N}`; a formatter raises on the brace,
    the fail-open swallows it, and the refusal ships as an approval."""
    assert "{0,N}" in assert_denied(FOUNDING)


def test_deny_reason_names_no_bypass():
    """The gate has no override, so the refusal must not invite one."""
    reason = assert_denied(FOUNDING).upper()
    assert "OVERRIDE" not in reason and "BYPASS" not in reason


# ----------------------------------------------------- one-property twin pairs

# (label, allowed command, refused twin). The twin flips exactly the property the
# label names.
TWINS = [
    ("trailing context only vs leading wildcard", CONTROL, FOUNDING),
    ("fixed-string scan", "grep -oF '.{0,9}x' " + STORE, "grep -oE '.{0,9}x' " + STORE),
    ("no -o", "grep -E '.{0,9}x' " + STORE, "grep -oE '.{0,9}x' " + STORE),
    ("extension", "grep -oE '.{0,9}x' $WORLD_PATH/n.md", "grep -oE '.{0,9}x' $WORLD_PATH/n.jsonl"),
    ("location", "grep -oE '.{0,9}x' agents/alpha/n.jsonl", "grep -oE '.{0,9}x' world/n.jsonl"),
    ("anchored at line start", "grep -oE '^.{0,9}x' " + STORE, "grep -oE '.{0,9}x' " + STORE),
    ("wildcard not leading", "grep -oE 'a.{0,9}x' " + STORE, "grep -oE '.{0,9}x' " + STORE),
    ("unbounded quantifier", "grep -oE '.{0,}x' " + STORE, "grep -oE '.{0,9}x' " + STORE),
    ("BRE: ERE spelling is a literal", "grep -o '.{0,9}x' " + STORE, "grep -o '.\\{0,9\\}x' " + STORE),
    ("ERE: BRE spelling is a literal", "grep -oE '.\\{0,9\\}x' " + STORE, "grep -oE '.{0,9}x' " + STORE),
    # : a bounded BRACKET EXPRESSION lead is the same hazard as the dot lead
    # (guard-2602: the bounded class is the slow form). One twin per dialect spelling.
    ("bracket lead, BRE: trailing context only",
     "grep -o 'x[^\"]\\{0,400\\}' " + STORE, "grep -o '[^\"]\\{0,600\\}x' " + STORE),
    ("bracket lead, ERE: trailing context only",
     "grep -oE 'x[^\"]{0,400}' " + STORE, "grep -oE '[^\"]{0,600}x' " + STORE),
    ("bracket lead: fixed-string scan",
     "grep -oF '[^\"]{0,600}x' " + STORE, "grep -oE '[^\"]{0,600}x' " + STORE),
    ("bracket lead: unbounded quantifier",
     "grep -oE '[^\"]{0,}x' " + STORE, "grep -oE '[^\"]{0,600}x' " + STORE),
    ("pattern file", "grep -o -f pats.txt " + STORE, "grep -o -e '.{0,9}x' -E " + STORE),
    ("rg fixed-string", "rg -o -F '.{0,9}x' " + STORE, "rg -o '.{0,9}x' " + STORE),
    ("no store operand", "cat foo | grep -oE '.{0,9}x'", "cat foo | grep -oE '.{0,9}x' " + STORE),
    ("balanced quotes", "grep -oE '.{0,9}x " + STORE, "grep -oE '.{0,9}x' " + STORE),
    ("quoted in a commit message", "git commit -m " + shlex.quote(FOUNDING), FOUNDING),
    ("quoted in an echo", "echo " + shlex.quote(FOUNDING) + " > notes.md", FOUNDING),
    ("heredoc documentation", "cat > notes.md <<'EOF'\n" + FOUNDING + "\nEOF", FOUNDING),
    ("interpreter-fed heredoc is executed", "cat > run.py <<'EOF'\n" + FOUNDING + "\nEOF",
     "bash <<'EOF'\n" + FOUNDING + "\nEOF"),
    # Variables assigned in the SAME command (shell state does not persist between
    # Bash calls). The first pair is the shape recorded in real traffic.
    ("variable holds a store", r'''F=/tmp/notes.jsonl; grep -o ".\{0,20000\}guard-4000" "$F"''',
     r'''F="$WORLD_PATH/aspirations.jsonl"; grep -o ".\{0,20000\}guard-4000" "$F"'''),
    ("variable never assigned in the command", r'''grep -oE ".{0,9}x" "$A"''',
     r'''A="$WORLD_PATH/a.jsonl"; grep -oE ".{0,9}x" "$A"'''),
    ("variable reassigned away from the world",
     r'''WORLD_PATH=/tmp/elsewhere; grep -oE ".{0,9}x" "$WORLD_PATH/a.jsonl"''',
     r'''grep -oE ".{0,9}x" "$WORLD_PATH/a.jsonl"'''),
    ("prefix assignment does not reach its own operands",
     r'''A="$WORLD_PATH/a.jsonl" grep -oE ".{0,9}x" "$A"''',
     r'''A="$WORLD_PATH/a.jsonl"; grep -oE ".{0,9}x" "$A"'''),
]


@pytest.mark.parametrize("label,allowed,refused", TWINS, ids=[t[0] for t in TWINS])
def test_twin_pair(label, allowed, refused):
    assert_approved(allowed)
    assert_denied(refused)


# ------------------------------------------------ spellings that must all deny

REFUSED_SPELLINGS = [
    ("ERE -oE", "grep -oE '.{0,700}" + LITERAL + ".{0,300}' " + STORE),
    ("egrep", "egrep -o '.{0,9}x' " + STORE),
    ("PCRE with braces var", "grep -P -o '.{0,300}x' \"${WORLD_PATH}/reasoning-bank.jsonl\""),
    ("rg through WORLD_DIR", "rg -o '.{0,300}x' \"$WORLD_DIR/guardrails.jsonl\""),
    ("long option", "grep --only-matching -E '.{0,9}x' world/pipeline.jsonl"),
    ("-e before -o", "grep -e '.{0,9}x' -E -o world/a.jsonl"),
    ("count option before the cluster", "grep -m 5 -noE '.{0,9}x' world/a.jsonl"),
    ("byte-offset cluster", "grep -obE '.{0,9}x' " + STORE),
    ("timeout prefix", "timeout 60 grep -oE '.{0,9}x' " + STORE),
    ("env prefix, redirect, pipe", "LC_ALL=C grep -oE '.{0,9}x' " + STORE + " 2>/dev/null | head"),
    ("after cd &&", "cd /tmp && grep -oE '.{0,9}x' " + STORE),
    ("glob over stores", "grep -oE '.{0,9}x' $WORLD_PATH/*.jsonl"),
    ("second line", "echo hi\ngrep -oE '.{0,9}x' " + STORE),
    ("{,N} quantifier", "grep -oE '.{,50}x' " + STORE),
    ("lower bound above zero", "grep -oE '.{1,200}x' " + STORE),
    ("after --", "grep -o -- '.\\{0,5\\}x' " + STORE),
    ("mid pipeline", "echo hi | grep -oE '.{0,9}x' " + STORE),
    ("subshell", "(grep -oE '.{0,9}x' " + STORE + ")"),
    ("rg -e", "rg -o -e '.{0,9}x' " + STORE),
    ("rg -E takes a value", "rg -E utf8 -o '.{0,9}x' " + STORE),
    ("grep -d takes a value", "grep -d skip -oE '.{0,9}x' " + STORE),
    ("full path with .exe", "/usr/bin/grep.exe -oE '.{0,9}x' " + STORE),
    ("braced variable", r'''F="$WORLD_PATH/a.jsonl"; grep -oE ".{0,9}x" "${F}"'''),
    ("chained variables", r'''WP=$WORLD_PATH; A="$WP/a.jsonl"; grep -oE ".{0,9}x" "$A"'''),
    ("exported variable", r'''export F="$WORLD_PATH/a.jsonl"; grep -oE ".{0,9}x" "$F"'''),
    ("pattern held in a variable", r'''P='.{0,9}x'; grep -oE "$P" $WORLD_PATH/a.jsonl'''),
]


@pytest.mark.parametrize("label,command", REFUSED_SPELLINGS, ids=[s[0] for s in REFUSED_SPELLINGS])
def test_refused_spelling(label, command):
    assert_denied(command)


# --------------------------------------------- ENVIRONMENT axis (guard-1515)

def test_textual_forms_deny_with_every_world_variable_absent():
    """The env axis: with WORLD_PATH/WORLD_DIR/MIND_WORLD all absent the gate
    cannot know the real root, but `$WORLD_PATH/...` and `world/...` still name a
    store and must still be refused. run_gate scrubs them by default; this pins it."""
    for name in ("WORLD_PATH", "WORLD_DIR", "MIND_WORLD"):
        assert name not in _env()
    assert_denied(FOUNDING)
    assert_denied("grep -oE '.{0,9}x' world/aspirations.jsonl")


def test_real_world_root_from_environment(tmp_path):
    root = (tmp_path / "world").as_posix()
    inside = "grep -oE '.{0,9}x' " + root + "/board/x.jsonl"
    outside = "grep -oE '.{0,9}x' " + (tmp_path / "other").as_posix() + "/x.jsonl"
    assert_denied(inside, WORLD_PATH=root)
    assert_approved(outside, WORLD_PATH=root)
    # The root is unknown with the variable absent: an absolute path is invisible.
    # Pinned so widening this is a decision, not an accident.
    assert_approved(inside)


# ----------------------------------------------------------------- fail-open

def test_non_bash_tool_is_approved():
    assert_approved(FOUNDING, tool_name="Read")


@pytest.mark.parametrize("raw", ["", "not json", "[]", "null", '{"tool_name": "Bash"}',
                                 '{"tool_name": "Bash", "tool_input": "x"}',
                                 '{"tool_name": "Bash", "tool_input": {"command": 5}}',
                                 '{"tool_name": "Bash", "tool_input": {"command": ""}}'])
def test_malformed_payloads_approve(raw):
    proc = subprocess.run([sys.executable, str(GATE)], input=raw, capture_output=True,
                          text=True, timeout=30, env=_env())
    assert proc.returncode == 0 and proc.stdout.strip() == ""


def test_predicate_type_boundary_fails_open():
    for bad in (None, 123, [], {}, b"grep"):
        assert P.find_violation(bad) is None


# ---------------------------------------------------- predicate components

def test_bounded_wildcard_is_dialect_aware():
    assert P._opens_with_bounded_wildcard(".{0,9}x", True)
    assert not P._opens_with_bounded_wildcard(".{0,9}x", False)
    assert P._opens_with_bounded_wildcard(".\\{0,9\\}x", False)
    assert not P._opens_with_bounded_wildcard(".\\{0,9\\}x", True)
    assert not P._opens_with_bounded_wildcard("x.{0,9}", True)
    assert not P._opens_with_bounded_wildcard(".{3}x", True), "a fixed count is not this hazard"


def test_option_values_never_become_the_pattern():
    parsed = P._parse_grep("grep", ["-m", "5", "-o", "-e", "-x-", "f.jsonl"])
    assert parsed["only_matching"] and parsed["patterns"] == ["-x-"]
    assert parsed["operands"] == ["f.jsonl"]
    # -r is recursion for grep and the replacement text for rg.
    assert P._parse_grep("grep", ["-r", "-o", "pat", "f"])["patterns"] == ["pat"]
    rg = P._parse_grep("rg", ["-r", "X", "-o", ".{0,9}a", "f"])
    assert rg["patterns"] == [".{0,9}a"] and rg["operands"] == ["f"]
    assert P._parse_grep("grep", ["-o", "-f", "pats.txt", "f"]) is None, "pattern unknown"
    assert P._parse_grep("grep", ["-o"]) is None, "no pattern"


def test_finding_carries_what_the_deny_needs():
    finding = P.find_violation(FOUNDING)
    assert finding["tool"] == "grep" and finding["guard"] == "guard-7453"
    assert finding["target"] == "$WORLD_PATH/aspirations.jsonl"
    assert finding["pattern"].startswith(".\\{0,260\\}")


# ------------------------------------------ WRAPPER, invocation environment

def _to_bash_path(p):
    s = str(p).replace("\\", "/")
    return "/" + s[0].lower() + s[2:] if len(s) >= 2 and s[1] == ":" else s


def run_wrapper(command):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    return subprocess.run([BASH, _to_bash_path(WRAPPER)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=60, env=_env())


def test_wrapper_denies_in_the_harness_environment():
    """No MIND_AGENT and no WORLD_* (the harness injects neither into a hook), run
    by absolute path as $CLAUDE_PROJECT_DIR does. A gate that passed only with a
    hand-run environment would hand-test green and never fire (guard-1742)."""
    proc = run_wrapper(FOUNDING)
    assert proc.returncode == 0 and proc.stderr.strip() == "", proc.stderr
    hso = json.loads(proc.stdout)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny" and "guard-7453" in hso["permissionDecisionReason"]
    sentinel = PROJECT_ROOT / "core" / "logs" / "hook-fires" / "leading-wildcard-grep-gate"
    assert sentinel.exists(), "hook-fire sentinel not written"


def test_wrapper_approves_the_positive_control():
    proc = run_wrapper(CONTROL)
    assert proc.returncode == 0 and proc.stdout.strip() == "" and proc.stderr.strip() == ""


def test_wrapper_recognises_the_real_world_root_through_paths_sh():
    """The wrapper sources _paths.sh, which exports WORLD_PATH; the predicate reads
    it. This is the only test that proves that export reaches the gate."""
    probe = subprocess.run(
        [BASH, "-c", "source " + shlex.quote(_to_bash_path(SCRIPTS / "_paths.sh"))
         + " 2>/dev/null; printf %s \"$WORLD_PATH\""],
        capture_output=True, text=True, timeout=60, env=_env())
    root = probe.stdout.strip()
    if not root:
        pytest.skip("no world directory resolves on this box; nothing to protect")
    proc = run_wrapper("grep -oE '.{0,9}x' " + root + "/aspirations.jsonl")
    assert proc.returncode == 0 and proc.stdout.strip(), "real-root spelling was not refused"
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ----------------------------------------------------------- WIRING (guard-1943)

def test_gate_is_wired_on_the_bash_matcher():
    """A gate that is not registered never runs, and every other test here would
    still pass. Assert the registration itself."""
    settings = hook_registry.effective_settings(json.loads(SETTINGS.read_text(encoding="utf-8")))
    commands = []
    for entry in settings.get("hooks", {}).get("PreToolUse", []):
        if "Bash" not in str(entry.get("matcher", "")):
            continue
        for hook in entry.get("hooks", []):
            commands.append(hook.get("command", ""))
    wired = [c for c in commands if "leading-wildcard-grep-gate.sh" in c]
    assert len(wired) == 1, (
        "leading-wildcard-grep-gate.sh must be registered exactly once on the "
        f"PreToolUse[Bash] matcher; registered commands: {commands}"
    )
