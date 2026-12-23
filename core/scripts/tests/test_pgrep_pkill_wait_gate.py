"""Pin : the PreToolUse[Bash] gate against self-matching pgrep/pkill waits.

The shell that runs a Bash call carries the whole command text in its own argv, so a
loop that polls ``pgrep -f PAT`` with a PAT that matches that text finds the shell it
runs in: ``while pgrep -f PAT`` never ends, ``until ! pgrep -f PAT`` never ends either,
and a pane wedged for 26 h (zeta, guard-1238). The gate denies that shape and advises on
a ``while``/``until`` sleep loop with no deadline.

Three layers, each driven in the shape production uses (guard-920, guard-4867):

* the predicate, with the goal's named positive (the exact zeta loop) and negative (a
  bare ``pgrep -f`` outside a loop) plus the forms the backtest over 157,543 real Bash
  commands turned up;
* a differential check of the predicate's self-match decision against the real
  ``pgrep`` on this box, which is the premise the whole gate stands on;
* the hook entry point (``pgrep-pkill-wait-gate.sh`` reading hook-shaped JSON on stdin)
  and the dispatcher that runs it as a registry child.
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import _pgrep_pkill_wait_predicate as pred  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

GATE_SH = SCRIPTS / "pgrep-pkill-wait-gate.sh"
LIVE_REGISTRY = ROOT / "core" / "config" / "hook-registry.json"
GATE_COMMAND = "bash $CLAUDE_PROJECT_DIR/core/scripts/pgrep-pkill-wait-gate.sh"

# The exact loop that wedged the zeta pane: goal , "loop 1".
ZETA_LOOP_1 = 'while pgrep -f "pytest core/scripts/tests" >/dev/null 2>&1; do sleep 20; done'


# --------------------------------------------------------------------------- predicate: refused

DENIED = [
    ("zeta_loop_1", ZETA_LOOP_1),
    ("until_negated", 'until ! pgrep -f "run-full-suite" >/dev/null 2>&1; do sleep 20; done'),
    ("pkill_in_while_body", 'while true; do pkill -f "stuck-worker"; sleep 5; done'),
    ("pkill_as_the_condition", "while pkill -f foo-job; do sleep 1; done"),
    ("pgrep_as_first_word_of_a_body", 'while true; do pgrep -f "foo-job" || break; sleep 5; done'),
    ("pgrep_behind_an_and_in_the_condition", 'while [ -n "$X" ] && pgrep -f "foo-job" >/dev/null; do sleep 3; done'),
    ("if_inside_a_for_loop", 'for i in 1 2 3; do if ! pgrep -f "foo-job"; then break; fi; sleep 5; done'),
    ("for_loop_poll_with_or_break", 'for i in $(seq 1 60); do pgrep -f "foo-job" >/dev/null || break; sleep 5; done'),
    ("capture_then_test_in_a_for_body",
     'for i in 1 2 3; do n=$(pgrep -cf "foo-job" 2>/dev/null || echo 0); [ "$n" = "0" ] && break; sleep 5; done'),
    ("timeout_wrapper_around_bash_c",
     "timeout 540 bash -c 'until ! pgrep -f \"iteration-close.sh --phase verify --goal g-115-9091\" >/dev/null 2>&1; do sleep 10; done'; W=$?"),
    ("timeout_wrapper_around_the_pgrep", 'while timeout 5 pgrep -f "foo-job"; do sleep 5; done'),
    ("multi_line", "cd /tmp\nwhile pgrep -f foo-job >/dev/null\ndo\n  sleep 5\ndone\n"),
    ("full_listing_flag_cluster", 'while pgrep -af "foo-job" >/dev/null; do sleep 5; done'),
    ("long_option", 'while pgrep --full "foo-job" >/dev/null; do sleep 5; done'),
    ("executed_heredoc", "bash <<'EOF'\nwhile pgrep -f foo-job >/dev/null; do sleep 5; done\nEOF\n"),
    # A loop header can follow another control word on the same simple command.
    ("loop_header_after_then", "if [ -f /tmp/x ]; then while pgrep -f foo-job >/dev/null; do sleep 1; done; fi"),
    ("loop_header_in_a_brace_group", "{ while pgrep -f foo-job >/dev/null; do sleep 1; done; }"),
    ("loop_header_after_do", "for i in 1 2; do while pgrep -f foo-job >/dev/null; do sleep 1; done; done"),
    # `);` is ONE token to shlex; unsplit, the loop after a command substitution went unseen.
    ("loop_after_a_command_substitution", 'N=$(wc -l < /tmp/x); while pgrep -f foo-job >/dev/null; do sleep 1; done'),
    # A .sh path on the run line does not hide the pattern from the parser (the heredoc mask is restored).
    ("pattern_ending_in_dot_sh", 'while pgrep -f "close.sh --phase verify" >/dev/null; do sleep 1; done'),
    # The bracket idiom is defeated as soon as the unbracketed literal is spelled anywhere else in the
    # same command: the shell's argv then carries it. Seen in a real transcript, where it ran unbounded.
    ("bracket_idiom_defeated_by_the_literal_in_an_echo",
     'until ! pgrep -f "[r]un-full-suite" >/dev/null 2>&1; do sleep 20; done; echo "run-full-suite process has exited"'),
    ("ignore_case_flag_reaches_a_differently_cased_literal",
     'while pgrep -fi "[f]oo-job" >/dev/null; do sleep 1; done; echo FOO-JOB done'),
    ("empty_override_does_not_clear", 'PGPLOP_GATE_OVERRIDE="" ; while pgrep -f foo-job; do sleep 1; done'),
]


@pytest.mark.parametrize("command", [c for _, c in DENIED], ids=[i for i, _ in DENIED])
def test_a_loop_on_a_self_matching_pgrep_is_refused(command):
    finding = pred.find_violation(command)
    assert finding, command
    assert finding["tool"] in ("pgrep", "pkill") and finding["guard"] == "guard-1238"


def test_the_finding_names_the_tool_and_the_pattern():
    finding = pred.find_violation(ZETA_LOOP_1)
    assert finding == {"tool": "pgrep", "pattern": "pytest core/scripts/tests", "guard": "guard-1238"}
    assert pred.find_violation("while true; do pkill -f x-worker; done")["tool"] == "pkill"


# --------------------------------------------------------------------------- predicate: allowed

ALLOWED = [
    # The goal's named negative: pgrep -f outside any loop.
    ("bare_pgrep", "pgrep -f pytest"),
    ("bare_pgrep_then_echo", 'pgrep -f "foo-job" && echo running'),
    # Anchored against the shell's own argv: these patterns cannot match the text.
    ("bracket_idiom_alone", 'until ! pgrep -f "[f]oo-job" >/dev/null 2>&1; do sleep 5; done'),
    ("escaped_dot_alone", 'while pgrep -f "foo\\.job" >/dev/null; do sleep 5; done'),
    ("exact_match_flag", 'while pgrep -fx "foo-job" >/dev/null; do sleep 5; done'),
    ("process_name_only_no_f", "while pgrep foo-job >/dev/null; do sleep 5; done"),
    ("case_sensitive_bracket_misses_a_differently_cased_literal",
     'while pgrep -f "[f]oo-job" >/dev/null; do sleep 1; done; echo FOO-JOB done'),
    # Waits that never ask the process table.
    ("pid_wait", "PID=$!; while kill -0 $PID 2>/dev/null; do sleep 1; done"),
    ("sentinel_wait", "while [ ! -f /tmp/done ]; do sleep 1; done"),
    ("log_marker_wait", 'until grep -q "^VERDICT" /tmp/run.log 2>/dev/null; do sleep 10; done'),
    # Text that only MENTIONS the loop: a written heredoc, quoted prose, an echo.
    ("written_heredoc", "cat > /tmp/w.sh <<'EOF'\nwhile pgrep -f foo-job; do sleep 5; done\nEOF\n"),
    # The shared stripper reads `sh` on the opener line as the interpreter; a .sh TARGET is a write.
    ("written_heredoc_to_a_dot_sh_target_redirect_first", "cat > /tmp/run.sh <<'EOF'\nuntil ! pgrep -f foo-job; do sleep 5; done\nEOF\n"),
    ("written_heredoc_to_a_dot_bash_target_redirect_last", "cat <<'EOF' > /tmp/run.bash\nuntil ! pgrep -f foo-job; do sleep 5; done\nEOF\n"),
    ("quoted_prose", 'echo "while pgrep -f foo-job; do sleep 5; done"'),
    ("echo_mentions_pgrep", "echo pgrep -f foo-job in a loop is wrong"),
    # A pgrep that is only a word list is bounded and is not a wait (backtest false positives).
    ("for_list_substitution", 'for p in $(pgrep -f "foo-job"); do echo "$p"; done'),
    ("for_list_inside_a_while_body",
     'ORCH=12345; while kill -0 $ORCH 2>/dev/null; do for p in $(pgrep -f "worker-run.sh Acme-Operator"); do kill -0 "$p"; done; sleep 10; done'),
    ("for_list_inside_a_for_body",
     'for round in 1 2; do for p in $(pgrep -f "selftest.sh"); do renice -n 19 -p "$p"; done; done'),
    # Documented blind spot: a pattern held in a variable cannot be read as a regex here.
    ("known_blind_spot_variable_pattern", 'PAT="foo-job"; while pgrep -f "$PAT" >/dev/null; do sleep 5; done'),
    # A genuine false positive clears with a reason.
    ("override_with_a_reason", 'PGPLOP_GATE_OVERRIDE="pattern is assembled at run time" ; while pgrep -f foo-job; do sleep 1; done'),
]


@pytest.mark.parametrize("command", [c for _, c in ALLOWED], ids=[i for i, _ in ALLOWED])
def test_a_command_that_cannot_self_match_is_not_refused(command):
    assert pred.find_violation(command) is None, command


@pytest.mark.parametrize("bad", [None, "", 123, ["while pgrep -f x; do :; done"], 'while pgrep -f "x; do sleep 1; done'])
def test_the_predicate_fails_open_on_anything_it_cannot_parse(bad):
    assert pred.find_violation(bad) is None
    assert pred.find_unbounded_wait(bad) is False


def test_a_run_of_punctuation_is_split_into_operators_and_redirects_survive():
    tokens = pred._tokenize("for i in $(seq 1 3); do pgrep -f x >/dev/null 2>&1 || break; done")
    assert ")" in tokens and ";" in tokens and "||" in tokens
    assert ");" not in tokens
    assert pred._split_operators(");") == [")", ";"]
    assert pred._split_operators(")&&") == [")", "&&"]
    assert pred._split_operators("2>&1") == ["2>&1"]  # not all punctuation: left alone
    assert pred._split_operators(">&") == [">&"] and pred._split_operators("&>") == ["&>"]


def test_an_oversize_command_is_approved_not_parsed():
    huge = ZETA_LOOP_1 + " # " + "x" * pred.MAX_COMMAND_CHARS
    assert pred.find_violation(huge) is None


def test_the_deny_text_carries_the_mechanism_the_alternatives_and_the_override():
    text = pred.deny_text(pred.find_violation(ZETA_LOOP_1))
    for needle in ("guard-1238", "g-115-3398", "kill -0", "sentinel", "bracket idiom", pred.OVERRIDE_TOKEN,
                   "pytest core/scripts/tests", "THIS command"):
        assert needle in text, needle


# --------------------------------------------------------------------------- predicate: the advisory

UNBOUNDED = [
    ("grep_marker_until", "until grep -q DONE /tmp/x.log; do sleep 5; done"),
    ("pid_while", "while kill -0 1234 2>/dev/null; do sleep 2; done"),
    ("while_true", "while true; do sleep 60; done"),
    ("multi_line", "cd /tmp\nuntil [ -f /tmp/ok ]\ndo\n  sleep 3\ndone\n"),
    ("nested_inside_a_for", "for i in 1 2; do until [ -f /tmp/ok ]; do sleep 1; done; done"),
    ("header_after_then", "if true; then while kill -0 1234 2>/dev/null; do sleep 2; done; fi"),
    ("loop_after_a_command_substitution", 'PID=$(cat /tmp/pid); while kill -0 "$PID" 2>/dev/null; do sleep 10; done'),
]
BOUNDED = [
    ("seconds_deadline", "END=$((SECONDS+60)); while [ $SECONDS -lt $END ]; do sleep 1; done"),
    ("epoch_deadline", 'END=$(( $(date +%s) + 60 )); while [ "$(date +%s)" -lt "$END" ]; do sleep 1; done'),
    # No -lt/-ge here, so the deadline marker alone must silence the advisory (a counter
    # operator in the cases above would hide a regression in the deadline check).
    ("seconds_deadline_equality_only", 'S=$SECONDS; until [ -f /tmp/ok ] || [ "$SECONDS" = "$((S+60))" ]; do sleep 1; done'),
    ("epoch_deadline_equality_only", 'E=$(date +%s); until [ -f /tmp/ok ] || [ "$(date +%s)" = "$((E+60))" ]; do sleep 1; done'),
    ("epochrealtime_equality_only", 'until [ -f /tmp/ok ] || [ "${EPOCHREALTIME%.*}" = "$END" ]; do sleep 1; done'),
    ("counter", "i=0; while [ $i -lt 10 ]; do i=$((i+1)); sleep 1; done"),
    ("for_loop", "for i in 1 2 3; do sleep 1; done"),
    ("read_loop", "while read -r l; do sleep 1; done < /tmp/list"),
    ("bare_sleep", "sleep 5"),
    ("sleep_after_the_loop", "until [ -f /tmp/ok ]; do :; done; sleep 5"),
    # The remedy the advisory itself recommends must silence it.
    ("timeout_wrapper_bounds_the_loop", "timeout 540 bash -c 'until grep -q DONE /tmp/x.log; do sleep 5; done'"),
    ("written_heredoc", "cat > /tmp/w.sh <<'EOF'\nwhile true; do sleep 5; done\nEOF\n"),
]


@pytest.mark.parametrize("command", [c for _, c in UNBOUNDED], ids=[i for i, _ in UNBOUNDED])
def test_a_sleep_loop_with_no_deadline_is_flagged(command):
    assert pred.find_unbounded_wait(command) is True, command


@pytest.mark.parametrize("command", [c for _, c in BOUNDED], ids=[i for i, _ in BOUNDED])
def test_a_bounded_or_loopless_sleep_is_not_flagged(command):
    assert pred.find_unbounded_wait(command) is False, command


# --------------------------------------------------------------------------- differential: the predicate against the real pgrep


def _real_pgrep_matches_its_own_shell(pattern, script_tail="", flags="-f"):
    """True when ``pgrep <flags> <pattern>``, run from a ``bash -c`` whose command line
    carries the script text, finds that shell. Returns the script too so the predicate
    can be asked the same question about the same text."""
    script = "pgrep %s %s >/dev/null; echo rc=$?%s" % (flags, shlex.quote(pattern), script_tail)
    done = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    rc = [ln for ln in done.stdout.splitlines() if ln.startswith("rc=")][-1]
    return rc == "rc=0", script


DIFFERENTIAL = [
    ("literal", "zq7k2lit", "", "-f"),
    ("bracket_alone", "[z]q7k2br", "", "-f"),
    ("bracket_with_the_literal_elsewhere", "[z]q7k2bl", "; echo zq7k2bl", "-f"),
    ("escaped_dot", "zq7k2\\.dot", "", "-f"),
    ("alternation", "zq7k2a|zq7k2b", "", "-f"),
    ("char_class_without_a_matching_literal", "zq7k2[0-9]cls", "", "-f"),
    ("char_class_with_a_matching_literal", "zq7k2[0-9]cls", "; echo zq7k25cls", "-f"),
    ("wildcard", "zq7k2.*wild", "", "-f"),
    ("ignore_case", "ZQ7K2CI", "", "-fi"),
    ("ignore_case_bracket_with_a_cased_literal", "[z]q7k2ic", "; echo ZQ7K2IC", "-fi"),
    ("case_sensitive_bracket_with_a_cased_literal", "[z]q7k2cs", "; echo ZQ7K2CS", "-f"),
]


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="needs procps pgrep")
@pytest.mark.parametrize("pattern,tail,flags", [(p, t, f) for _, p, t, f in DIFFERENTIAL], ids=[i for i, _, _, _ in DIFFERENTIAL])
def test_the_predicates_self_match_decision_agrees_with_the_real_pgrep(pattern, tail, flags):
    actual, script = _real_pgrep_matches_its_own_shell(pattern, tail, flags)
    predicted = pred._self_matches(pattern, script, "i" in flags.lstrip("-").replace("f", ""))
    assert predicted == actual, (pattern, script, "predicted", predicted, "pgrep", actual)


# --------------------------------------------------------------------------- the hook entry point, in production shape


def _hook(command, tool="Bash", drop_env=()):
    payload = {"tool_name": tool, "tool_input": {"command": command}}
    env = dict(os.environ)
    for key in drop_env:
        env.pop(key, None)
    done = subprocess.run([BASH, str(GATE_SH)], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0, done.stderr  # hook contract: never non-zero
    return done.stdout.strip(), done.stderr


def _decision(stdout):
    return json.loads(stdout)["hookSpecificOutput"]["permissionDecision"]


def test_the_hook_denies_the_zeta_loop():
    out, err = _hook(ZETA_LOOP_1)
    assert _decision(out) == "deny"
    reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "guard-1238" in reason and "pytest core/scripts/tests" in reason
    assert err == ""


def test_the_hook_denies_with_no_agent_binding_in_the_environment():
    out, _ = _hook(ZETA_LOOP_1, drop_env=("MIND_AGENT", "MIND_SID", "MIND_WORLD", "MIND_META"))
    assert _decision(out) == "deny"


def test_the_hook_approves_a_bare_pgrep_with_empty_stdout():
    out, _ = _hook("pgrep -f pytest")
    assert out == ""


def test_the_hook_advises_on_an_unbounded_wait_without_denying():
    out, _ = _hook("until grep -q DONE /tmp/x.log; do sleep 5; done")
    assert _decision(out) == "allow"
    assert "no deadline" in out and "timeout" in out


def test_an_advisory_leaves_the_gates_own_stderr_empty():
    # The wrapper appends the .py's stderr to the breakage log, where a non-empty file marks a
    # broken gate; the advisory text must ride stdout only (). Run the .py itself,
    # because under the wrapper the stderr goes to the log, not to the caller.
    payload = {"tool_name": "Bash", "tool_input": {"command": "until grep -q DONE /tmp/x.log; do sleep 5; done"}}
    done = subprocess.run([shutil.which("python3") or "python3", str(GATE_SH.with_suffix(".py"))], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0
    assert _decision(done.stdout.strip()) == "allow" and "no deadline" in done.stdout
    assert done.stderr == ""


def test_a_denied_loop_is_denied_not_merely_advised_when_it_also_has_no_deadline():
    out, _ = _hook(ZETA_LOOP_1)  # the zeta loop sleeps with no deadline too
    assert _decision(out) == "deny"


def test_the_hook_ignores_a_tool_that_is_not_bash():
    out, _ = _hook(ZETA_LOOP_1, tool="Write")
    assert out == ""


@pytest.mark.parametrize("stdin", ["", "not json", "[]", '{"tool_name": "Bash"}', '{"tool_name": "Bash", "tool_input": 5}',
                                   '{"tool_name": "Bash", "tool_input": {"command": 7}}'])
def test_the_hook_fails_open_on_malformed_input(stdin):
    done = subprocess.run([BASH, str(GATE_SH)], input=stdin, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == ""


# --------------------------------------------------------------------------- registration: the dispatcher form


def _project(tmp_path):
    """A project dir of the dispatcher's own. It writes a sentinel, an anomaly log and a launch ledger under core/logs of the
    project it is given, so run against ROOT every call of this test would join the counts of the real ones (g-115-13874).
    The registry command keeps its $CLAUDE_PROJECT_DIR form and lands on a shim that runs this checkout's gate."""
    project = tmp_path / "project"
    (project / "core" / "logs").mkdir(parents=True)
    (project / "core" / "scripts").mkdir()
    (project / "core" / "scripts" / "pgrep-pkill-wait-gate.sh").write_bytes(('exec bash "%s"\n' % GATE_SH.as_posix()).encode())
    return project


def _dispatch(command, registry, project):
    payload = {"session_id": "s-1", "cwd": str(ROOT), "hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": command}, "tool_use_id": "t-1"}
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.update({"CLAUDE_PROJECT_DIR": str(project), "HOOK_DISPATCHER_REGISTRY": str(registry), "HOOK_DISPATCHER_SEMANTICS": "parallel"})
    return subprocess.run([BASH, (SCRIPTS / "hook-dispatcher.sh").as_posix(), "pre"], input=json.dumps(payload).encode(),
                          capture_output=True, env=env, timeout=60)


def test_the_dispatcher_runs_the_gate_as_a_registry_child(tmp_path):
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema": 1, "hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": GATE_COMMAND, "timeout": 15}]}]}}), encoding="utf-8")
    project = _project(tmp_path)
    denied = _dispatch(ZETA_LOOP_1, registry, project)
    assert denied.returncode == 0, denied.stderr
    assert _decision(denied.stdout.decode()) == "deny"
    assert "guard-1238" in denied.stdout.decode()
    assert _dispatch("pgrep -f pytest", registry, project).stdout.strip() == b""
    # both calls are in the project's own ledger, so neither reached the live tree's (a day boundary may split the file)
    assert sum(p.stat().st_size for p in (project / "core" / "logs" / "hook-launches").glob("*/pre.1.Bash")) == 2


def test_the_live_registry_registers_the_gate_once_for_bash_with_a_timeout():
    registry = json.loads(LIVE_REGISTRY.read_text(encoding="utf-8"))
    found = [(block.get("matcher"), hook) for block in registry["hooks"]["PreToolUse"] for hook in block["hooks"]
             if hook.get("command") == GATE_COMMAND]
    assert len(found) == 1, found
    matcher, hook = found[0]
    assert matcher == "Bash" and hook["type"] == "command"
    assert isinstance(hook.get("timeout"), int) and 0 < hook["timeout"] <= 30


def test_the_live_dispatcher_lists_the_gate_among_the_children_a_bash_call_runs():
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.update({"CLAUDE_PROJECT_DIR": str(ROOT), "HOOK_DISPATCHER_SEMANTICS": "parallel"})
    env.pop("HOOK_DISPATCHER_REGISTRY", None)
    done = subprocess.run([BASH, (SCRIPTS / "hook-dispatcher.sh").as_posix(), "explain", "pre", "Bash"], capture_output=True, env=env, timeout=60)
    assert done.returncode == 0, done.stderr
    commands = [child["command"] for child in json.loads(done.stdout)["children"]]
    assert GATE_COMMAND in commands
