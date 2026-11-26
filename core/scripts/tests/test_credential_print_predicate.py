"""Tests for the credential-print check (guard-6847, guard-1563): _credential_print_predicate.py and its wiring as the
second check of xtrace-credential-gate.

Every test drives behaviour. The deny table is the measured leak shapes from an 11-Body worker fleet (3 days, 25
refusals on replay), with names made generic; the allow table is guard-6847's own INSTEAD plus the shapes a working
agent uses that only LOOK like a credential read (a grep for the file's name in a script, a heredoc that mentions it,
a value captured by a substitution). A false refusal here costs every agent a retry, so the allow table is as much
the spec as the deny table.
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
GATE_PY = CORE_SCRIPTS / "xtrace-credential-gate.py"
GATE_SH = CORE_SCRIPTS / "xtrace-credential-gate.sh"

sys.path.insert(0, str(CORE_SCRIPTS))
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pred = _load("cred_print_pred", CORE_SCRIPTS / "_credential_print_predicate.py")
P = pred.prints_secret_values

LEAKS = [
    # the measured shapes, names made generic
    'grep -n "" /opt/app/.env.local | sed -n \'1,60p\'',
    'cat /opt/app/.env.local 2>/dev/null | grep -n "OBJSTORE\\|STORAGE\\|ENVIRONMENT" | head -40',
    'env | sort | grep -i "agent\\|home\\|path" | head -40',
    "bash -c 'bash -lc \"env | grep -i path\"' 2>&1",
    "bash -lc 'cat /proc/self/environ | tr \"\\0\" \"\\n\" | grep -i -E \"home|path\"'",
    "tr '\\0' '\\n' < /proc/$PID/environ | grep -Ei 'KEY|TOKEN|SECRET' | sort",
    "tr '\\0' '\\n' < /proc/4242/environ | grep -iE '^(APP|STORAGE|PATH)'",
    'env | grep -i "SUBAGENT\\|OVERRIDE" | cut -c1-140',
    # the remaining doors
    'printenv | grep -i token',
    'printenv ACME_API_KEY',
    "grep -E '^(STORAGE_BACKEND|ACME_SECRET)=' .env.local",
    'cat .env',
    'export -p | grep ACME',
    'declare -x',
    'strings /proc/1234/environ',
    'diff .env.local .env.example',
    'xargs -0 -n1 < /proc/self/environ',
    "awk -F= '{print $1, $2}' .env.local",
    "grep -n ACME .env.local | sed 's/x/y/'",
    'timeout 20 cat .env.local',
    '( cat .env.local )',
    'source .env.local && env | grep -i acme',
]

SAFE = [
    # presence and counts
    'grep -c ACME .env.local', 'grep -q "^ACME_URL=" .env.local', 'grep -l ACME .env.local', 'env | wc -l',
    'env | grep -c ACME',
    # names only
    'cut -d= -f1 .env.local', "cut -d '=' -f 1 .env.local", 'env | cut -d= -f1 | grep -i acme',
    "awk -F= '{print $1}' .env.local", "awk -F= '{print $1, length($2)}' .env.local",
    "tr '\\0' '\\n' < /proc/$PID/environ | cut -d= -f1",
    # exact, non-secret names
    "env | grep '^AGENT_NAME='", "env | grep -E '^(STORAGE_BACKEND|AGENT_NAME)='",
    "tr '\\0' '\\n' < /proc/$PID/environ | grep -E '^(STORAGE_BACKEND|AGENT_NAME)='",
    "sed -n '/^STORAGE_BACKEND=/p' .env.local", 'grep "^STORAGE_BACKEND=\\|^AGENT_NAME=" .env.local',
    # masked
    "sed 's/=.*//' .env.local", "grep -n ACME .env.local | sed 's/=.*/=<redacted>/'",
    "env | grep -i -E 'STORAGE|ACME' | sed 's/\\(KEY\\|SECRET\\|TOKEN\\)=.*/\\1=<masked>/'",
    "env | grep -i acme | sed 's/=\\(.\\{4\\}\\).*/=\\1.../'",
    # not printed
    'env | grep -i acme > /tmp/x 2>&1', 'cat .env.local >/dev/null', 'source .env.local && do_thing',
    "sed -i 's/^OLD=/NEW=/' .env.local",
    'KEY=$(grep \'^ACME_API_KEY=\' .env.local | cut -d= -f2-); curl -K - <<CFG\nheader = "X: $KEY"\nCFG',
    'export $(grep -v "^#" .env.local | xargs)', 'V=$( env | grep -i acme )',
    # only LOOKS like a credential read
    'grep -rn "env.local" core/scripts/', 'grep -n ".env.local" deploy.sh', 'cat .env.example', 'ls -la .env.local',
    'env -u FOO python3 x.py', '/usr/bin/env python3 -c "print(1)"', 'printenv HOME', 'export PATH=/x:$PATH',
    'cat <<EOF\ncat .env.local\nEOF', 'echo done # cat .env.local', 'git status --short', 'set -euo pipefail; echo ok',
    'while IFS== read -r k v; do echo "$k"; done < .env.local',
    # unbalanced input fails open
    'cat .env.local "unterminated',
]


@pytest.mark.parametrize("cmd", LEAKS)
def test_a_leak_shape_is_refused(cmd):
    assert P(cmd), "refusal expected for: " + cmd


@pytest.mark.parametrize("cmd", SAFE)
def test_a_values_free_form_is_allowed(cmd):
    assert P(cmd) is None, "no refusal expected for: {} (got {})".format(cmd, P(cmd))


def test_the_reason_names_the_source_it_saw():
    assert "/proc/$PID/environ" in P("tr '\\0' '\\n' < /proc/$PID/environ | grep -i path")
    assert ".env.local" in P('grep -n "" .env.local')
    assert "ACME_SECRET" in P("grep -E '^(STORAGE_BACKEND|ACME_SECRET)=' .env.local")


def _run_gate(command, project_root=None, raw=None):
    payload = raw if raw is not None else json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    env = os.environ.copy()
    if project_root:
        env["PROJECT_ROOT"] = project_root
    return subprocess.run([sys.executable, str(GATE_PY)], input=payload, capture_output=True, text=True,
                          timeout=30, env=env)


def _decision(proc):
    assert proc.returncode == 0, "a hook must never exit non-zero"
    out = proc.stdout.strip()
    return json.loads(out)["hookSpecificOutput"] if out else None


def test_the_gate_refuses_a_leak_and_names_every_values_free_form():
    with tempfile.TemporaryDirectory() as t:
        hs = _decision(_run_gate('grep -n "" .env.local', project_root=t))
    assert hs and hs["permissionDecision"] == "deny"
    reason = hs["permissionDecisionReason"]
    assert "guard-6847" in reason and ".env.local" in reason
    for form in ("cut -d= -f1", "grep -E '^(NAME_ONE|NAME_TWO)='", "env-read.sh has NAME", "sed 's/=.*/=<masked>/'"):
        assert form in reason, "the deny must give the values-free form: " + form
    assert "OVERRIDE" not in reason, "a refusal that names a bypass is an instruction"


def test_the_gate_approves_a_values_free_form():
    with tempfile.TemporaryDirectory() as t:
        assert _decision(_run_gate("env | cut -d= -f1", project_root=t)) is None


def test_the_operator_switch_turns_only_this_check_off_on_its_box():
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / "core" / "logs").mkdir(parents=True)
        (Path(t) / "core" / "logs" / "credential-print-gate-off").write_text("", encoding="utf-8")
        assert _decision(_run_gate('grep -n "" .env.local', project_root=t)) is None


def test_the_gate_fails_open_on_garbage_stdin():
    assert _decision(_run_gate(None, raw="not json at all")) is None


def test_the_shell_wrapper_prefilter_does_not_skip_the_print_check():
    """The wrapper leaves before python when the raw payload holds none of its needles. If 'env' were dropped from
    them, every refusal above would still pass at the python level while the live hook skipped them all."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": 'grep -n "" /opt/app/.env.local'}})
    proc = subprocess.run([BASH, str(GATE_SH)], input=payload, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0
    out = proc.stdout.strip()
    assert out and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny", proc.stderr[-500:]
