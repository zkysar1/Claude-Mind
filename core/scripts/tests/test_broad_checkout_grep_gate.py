"""Tests for the broad-checkout grep gate ().

guard-1451: every deny/approve case is BEHAVIORAL -- it spawns the real gate as a subprocess,
feeds it a real PreToolUse payload on stdin and asserts the decision. Every ALLOWED shape has a
TWIN that differs in one property and must be REFUSED, so an allow that passes for an unrelated
reason (an early exit, a mis-parse) shows up.

The predicate reads no files, so the cases use a fake checkout (/srv/mind-co) passed through the
environment the wrapper would export; only the wrapper cases use this box's real paths.
guard-1742: the wrapper cases run in the harness's environment (no MIND_*, no WORLD_*) through
the wrapper's absolute path. guard-1943: the last test asserts the registration.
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
GATE = SCRIPTS / "broad-checkout-grep-gate.py"
WRAPPER = SCRIPTS / "broad-checkout-grep-gate.sh"
SETTINGS = PROJECT_ROOT / ".claude" / "settings.json"
REGISTRY = PROJECT_ROOT / "core" / "config" / "hook-registry.json"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402
import _broad_checkout_grep_predicate as P  # noqa: E402
import hook_registry  # noqa: E402

_SCRUB_PREFIXES = ("MIND_", "WORLD_", "META_", "STORAGE_", "ENVIRONMENT_", "BODY_")
_SCRUB_KEYS = ("PROJECT_ROOT", "CLAUDE_PROJECT_DIR", "CLAUDECODE", "ZAKCODE_SESSION")

ROOT = "/srv/mind-co"
WORLD = ROOT + "/.mind-data/world"
META = ROOT + "/.mind-data/meta"
PATHS = {"PROJECT_ROOT": ROOT, "WORLD_PATH": WORLD, "META_PATH": META}
ZAK = dict(PATHS, ZAKCODE_SESSION="test-session")
CC = dict(PATHS, CLAUDECODE="1")
# The 2026-11-28 search, in structure: a goal id, the checkout root, include filters and
# post-filters that do not shrink the read.
FOUNDING = ('grep -rln "g-000-01" ' + ROOT + ' --include="*.md" --include="*.yaml" 2>/dev/null '
            '| grep -v "\\.git/" | head -20')


def _env(**overrides):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_SCRUB_PREFIXES) and k not in _SCRUB_KEYS}
    env.update(overrides)
    return env


def run_gate(command, cwd=None, tool_name="Bash", env=None):
    payload = {"tool_name": tool_name, "tool_input": {"command": command}}
    if cwd is not None:
        payload["cwd"] = cwd
    proc = subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=30, env=_env(**(env or ZAK)))
    return proc.returncode, proc.stdout


def assert_denied(command, cwd=None, env=None):
    rc, out = run_gate(command, cwd=cwd, env=env)
    assert rc == 0, f"gate must always exit 0; got {rc}"
    assert out.strip(), f"expected a deny payload, got empty stdout for: {command}"
    hso = json.loads(out)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny", hso
    return hso["permissionDecisionReason"]


def assert_approved(command, cwd=None, tool_name="Bash", env=None):
    rc, out = run_gate(command, cwd=cwd, tool_name=tool_name, env=env)
    assert rc == 0, f"gate must always exit 0; got {rc}"
    assert out.strip() == "", f"expected approve (empty stdout), got: {out[:400]}"


# ------------------------------------------------------------ the founding search, per harness

def test_founding_search_is_denied_under_zakcode():
    reason = assert_denied(FOUNDING)
    assert "broad-checkout-grep-gate" in reason and ROOT in reason
    for alternative in ("aspirations-query.sh --goal-field id", "git log --oneline --grep",
                        "git -C " + ROOT + " grep -n '<pattern>' -- core .claude mind_api",
                        WORLD + "/knowledge", "rg -n", "--exclude-dir", "BROAD_GREP_OK="):
        assert alternative in reason, alternative
    # The framework-code advice is git grep over tracked files (78 ms on a worker), not grep -rn
    # over the same folders (2.9 s warm: core also holds untracked logs).
    assert "grep -rn '<pattern>' " + ROOT + "/core" not in reason


def test_founding_search_is_approved_under_claude_code():
    """Claude Code's grep is an ignore-aware ugrep (guard-7435): the same read is fast there."""
    assert_approved(FOUNDING, env=CC)


def test_unknown_harness_and_both_markers_approve():
    assert_approved(FOUNDING, env=PATHS)
    assert_approved(FOUNDING, env=dict(ZAK, CLAUDECODE="1"))


# ------------------------------------------------------------ which roots

@pytest.mark.parametrize("operand", [ROOT, ROOT + "/", ROOT + "/.", '"' + ROOT + '"', WORLD, WORLD + "/",
                                     META, ROOT + "/.mind-data", ROOT + "/.mind-data/"])
def test_every_broad_root_is_denied(operand):
    assert_denied("grep -rn 'x' " + operand)


@pytest.mark.parametrize("operand", [ROOT + "/core", ROOT + "/.claude/rules", WORLD + "/knowledge",
                                     WORLD + "/conventions/a.md", ROOT + "/agents", "/tmp", "/srv/other-repo"])
def test_a_root_below_or_beside_the_checkout_is_approved(operand):
    assert_approved("grep -rn 'x' " + operand)


def test_a_root_above_the_checkout_is_denied_but_not_the_filesystem_root():
    """A worker helper's grep -r of /opt read the checkout and more (274 s in 3 hours, 2026-11-29)."""
    assert_denied("grep -rn 'x' /srv")
    assert_denied("grep -rn 'x' /srv/")
    assert_denied("grep -rIn 'x' /srv --include='*.py'")
    assert_approved("grep -rn 'x' /srv/other-repo")
    assert_approved("grep -rn 'x' /")


def test_world_variable_spelled_as_a_root_is_denied_and_below_it_approved():
    assert_denied('grep -rn x "$WORLD_PATH"')
    assert_denied("grep -rn x ${PROJECT_ROOT}/")
    assert_approved('grep -rn x "$WORLD_PATH/conventions"')


def test_variable_assigned_in_the_command_is_followed():
    assert_denied('D=' + ROOT + '; grep -rn x "$D"')
    assert_approved('D=' + ROOT + '/core; grep -rn x "$D"')


def test_an_unresolvable_variable_is_approved():
    assert_approved('grep -rn x "$SOMEWHERE"')


# ------------------------------------------------------------ relative roots and cd

def test_dot_in_the_checkout_is_denied_and_named_subfolders_approved():
    assert_denied("grep -rn x .", cwd=ROOT)
    assert_denied("grep -rn x ./", cwd=ROOT)
    assert_approved("grep -rn x core .claude", cwd=ROOT)
    assert_approved("grep -rn x .", cwd="/tmp")


def test_no_operand_searches_the_working_folder():
    assert_denied("grep -rn x", cwd=ROOT)
    assert_approved("grep -rn x", cwd="/tmp")


def test_an_absolute_cd_is_followed_and_any_other_cd_is_unknown():
    assert_denied("cd " + ROOT + " && grep -rn x .", cwd="/tmp")
    assert_approved("cd /tmp && grep -rn x .", cwd=ROOT)
    assert_approved("cd - && grep -rn x .", cwd=ROOT)
    assert_approved("cd core && grep -rn x .", cwd=ROOT)


def test_a_relative_operand_resolves_against_the_working_folder():
    assert_denied("grep -rn x .mind-data", cwd=ROOT)
    assert_approved("grep -rn x .mind-data/world/knowledge", cwd=ROOT)


# ------------------------------------------------------------ which greps

@pytest.mark.parametrize("flags", ["-r", "-R", "-rn", "-nR", "-rln", "--recursive", "--dereference-recursive",
                                   "-d recurse", "--directories=recurse", "-irw"])
def test_every_recursive_spelling_is_denied(flags):
    assert_denied("grep " + flags + " x " + ROOT)


def test_a_grep_that_is_not_recursive_is_approved():
    assert_approved("grep -n x " + ROOT + "/core/scripts/a.py")
    assert_approved("grep -c x " + ROOT)  # GNU grep refuses a directory without -r: no read


def test_option_values_are_never_read_as_flags():
    assert_approved("grep -e r " + ROOT)
    assert_approved("grep -erx " + ROOT)
    assert_approved("grep --regexp=r " + ROOT)
    assert_denied("grep -re x " + ROOT)


def test_egrep_is_covered_and_rg_find_and_git_grep_are_not():
    assert_denied("egrep -rn 'a|b' " + ROOT)
    assert_approved("rg -n x " + ROOT)
    assert_approved("find " + ROOT + " -name '*.md'")
    assert_approved("git grep -n x")


def test_an_exclude_dir_that_skips_the_mirror_and_the_override_pass_and_their_twins_do_not():
    assert_approved("grep -rn x " + ROOT + " --exclude-dir=.mind-data --exclude-dir=.git")
    assert_approved("grep -rn --exclude-dir .mind-data x " + ROOT)
    assert_approved("BROAD_GREP_OK=stale-claim-sweep grep -rn x " + ROOT)
    assert_denied("grep -rn x " + ROOT + " --exclude=*.pyc")


def test_an_exclude_dir_counts_only_when_it_skips_the_mirror():
    """A worker helper's grep -rIn --exclude-dir=.git --exclude-dir=build ... of the checkout ran 2 to 10
    minutes a call (3 calls, 729 s, 2026-11-29): excluding .git and build left the mirror in the read."""
    assert_denied("grep -rIn --exclude-dir=.git --exclude-dir=build --exclude-dir=node_modules x " + ROOT)
    assert_denied("grep -rn --exclude-dir .git x " + ROOT)
    assert_denied("grep -rn --exclude-dir=.git x /srv")
    assert_approved("grep -rIn --exclude-dir=.git --exclude-dir=.mind-data x " + ROOT)
    assert_approved("grep -rn --exclude-dir={.git,.mind-data} x " + ROOT)
    assert_approved("grep -rn --exclude-dir='.*' x " + ROOT)
    assert_approved("grep -rn --exclude-dir=world --exclude-dir=meta x " + ROOT)
    assert_approved("grep -rn --exclude-dir=.mind-data x /srv")
    # A root that IS the mirror: any --exclude-dir is a scoped read inside it (the deny's own advice).
    assert_approved("grep -rn --exclude-dir=telemetry x " + WORLD)
    assert_denied("grep -rn x " + WORLD)
    # A checkout that holds no mirror: the old rule (any --exclude-dir) still applies there.
    outside = {"PROJECT_ROOT": ROOT, "WORLD_PATH": "/data/world", "ZAKCODE_SESSION": "test-session"}
    assert_approved("grep -rn --exclude-dir=.git x " + ROOT, env=outside)
    assert_denied("grep -rn x " + ROOT, env=outside)


def test_a_glob_operand_is_approved():
    assert_approved("grep -rn x " + ROOT + "/*")


def test_text_that_only_mentions_the_search_is_approved():
    assert_approved('echo "grep -rn x ' + ROOT + '"')
    assert_approved("cat <<'EOF'\ngrep -rn x " + ROOT + "\nEOF")
    assert_approved("ssh peer \"grep -rn x " + ROOT + "\"")
    assert_denied("cat <<'EOF' > /dev/null\nnote\nEOF\ngrep -rn x " + ROOT)


def test_a_later_command_in_a_chain_is_found():
    assert_denied("ls /tmp; date && grep -rn x " + ROOT + " | head")


# ------------------------------------------------------------ fail open

@pytest.mark.parametrize("raw", ["", "not json", "[]", "null", '{"tool_name": "Bash"}',
                                 '{"tool_name": "Bash", "tool_input": {"command": 7}}'])
def test_malformed_payloads_approve(raw):
    proc = subprocess.run([sys.executable, str(GATE)], input=raw, capture_output=True, text=True,
                          timeout=30, env=_env(**ZAK))
    assert proc.returncode == 0 and proc.stdout.strip() == ""


def test_another_tool_is_approved():
    assert_approved(FOUNDING, tool_name="Read")


def test_predicate_type_boundary_fails_open():
    assert P.find_violation(None, ZAK) is None
    assert P.find_violation(["grep"], ZAK) is None
    assert P.find_violation("grep -rn x " + ROOT, {"ZAKCODE_SESSION": "s"}) is None  # no roots known


def test_broad_roots_from_the_environment():
    assert P.broad_roots(PATHS) == {ROOT, WORLD, META, ROOT + "/.mind-data", "/srv"}  # /srv: an ancestor
    outside = {"PROJECT_ROOT": ROOT, "WORLD_PATH": "/data/world"}
    assert P.broad_roots(outside) == {ROOT, "/data/world", "/srv"}  # an outside mirror adds no parent
    assert P.broad_roots({"PROJECT_ROOT": "/"}) == set()
    assert P.mirror_names(PATHS) == {"world", "meta", ".mind-data"}
    assert P.mirror_names(outside) == {"world"}


# ------------------------------------------------------------ the wrapper, in the harness's environment

def _to_bash_path(p):
    s = str(p).replace("\\", "/")
    return "/" + s[0].lower() + s[2:] if len(s) >= 2 and s[1] == ":" else s


def _real_root():
    probe = subprocess.run(
        [BASH, "-c", "source " + shlex.quote(_to_bash_path(SCRIPTS / "_paths.sh")) + " 2>/dev/null; printf %s \"$PROJECT_ROOT\""],
        capture_output=True, text=True, timeout=60, env=_env())
    return probe.stdout.strip()


def run_wrapper(command, **env):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    return subprocess.run([BASH, _to_bash_path(WRAPPER)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=60, env=_env(**env))


def test_wrapper_denies_under_zakcode_with_the_real_checkout_root():
    root = _real_root()
    if not root:
        pytest.skip("no checkout root resolves on this box")
    proc = run_wrapper("grep -rn 'x' " + root, ZAKCODE_SESSION="test-session")
    assert proc.returncode == 0 and proc.stderr.strip() == "", proc.stderr
    hso = json.loads(proc.stdout)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny" and "broad-checkout-grep-gate" in hso["permissionDecisionReason"]
    assert (PROJECT_ROOT / "core" / "logs" / "hook-fires" / "broad-checkout-grep-gate").exists()


def test_wrapper_approves_outside_zakcode_and_below_the_root():
    root = _real_root()
    if not root:
        pytest.skip("no checkout root resolves on this box")
    for proc in (run_wrapper("grep -rn 'x' " + root),
                 run_wrapper("grep -rn 'x' " + root, ZAKCODE_SESSION="s", CLAUDECODE="1"),
                 run_wrapper("grep -rn 'x' " + root + "/core", ZAKCODE_SESSION="s")):
        assert proc.returncode == 0 and proc.stdout.strip() == "" and proc.stderr.strip() == "", proc.stdout


# ------------------------------------------------------------ wiring (guard-1943)

def test_gate_is_wired_once_on_the_bash_matcher_with_its_needle():
    settings = hook_registry.effective_settings(json.loads(SETTINGS.read_text(encoding="utf-8")))
    commands = [h.get("command", "") for e in settings.get("hooks", {}).get("PreToolUse", [])
                if "Bash" in str(e.get("matcher", "")) for h in e.get("hooks", [])]
    assert sum("broad-checkout-grep-gate.sh" in c for c in commands) == 1, commands
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    entries = [h for e in registry["hooks"]["PreToolUse"] if e.get("matcher") == "Bash"
               for h in e.get("hooks", []) if "broad-checkout-grep-gate.sh" in h.get("command", "")]
    assert len(entries) == 1 and entries[0].get("needles") == ['"command".*grep'], entries
