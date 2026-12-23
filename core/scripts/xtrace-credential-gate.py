"""PreToolUse[Bash] gate — Layer A of the guard-2846 xtrace/credential defense.

Refuses a Bash command that enables shell tracing on a script which sources the
credential loader, because the trace prints every secret in that environment to
a transcript that persists. Layer B is guard-2846 itself (already correctly
worded -- this gate deliberately does not restate it, and no new rule file was
added). Layer C is xtrace-credential-audit.py, the detective for when the hook
fails open.

WHY A GATE AND NOT MORE GUARDRAIL TEXT (goal g-115-6400). guard-2846 sat at
times_active 17 / times_helpful 0. Its wording is correct and complete; the
PLACEMENT is the defect. Its trigger fires only for someone already reaching for
xtrace with the hazard in mind -- but the pull toward xtrace is strongest when a
script fails SILENTLY, which is exactly the case where nothing prompts a
retrieval, because there is no error text to search on and the probe feels like
information-gathering rather than a decision. A defence reachable only by
someone who already suspects the hazard cannot cover the case where the hazard
is invisible. This moves it to the moment of use.

The predicate lives in _xtrace_credential_predicate.py and is shared with the
detective, so the two layers cannot disagree about what "bad" means.

SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
PreToolUse hook contract.

Escape hatch: `XTRACE_CREDENTIAL_GATE_OVERRIDE="<reason>"` in the command, at a
shell-word boundary, with a non-empty quoted reason. Naming the token without
that construct does NOT suppress the gate (g-115-10247: the old `token anywhere`
contract meant a runbook explaining the bypass silently disarmed it).
Deliberate and auditable, following the gradle-tests precedent -- never a silent
fail-open.

SECOND CHECK: PRINTING A CREDENTIAL STORE (guard-6847, guard-1563). The same leak
by a shorter door: a command that prints an env file, /proc/<pid>/environ or the
environment, selected by a prefix, a substring or nothing, writes every secret it
matches into the transcript. Measured over an 11-Body worker fleet, 3 days: 25
such commands, 9 of which printed secret values, each written to read one config
value. The predicate is _credential_print_predicate.py; its docstring lists what
stays allowed (names only, presence, exact names, masked) and what it cannot see.
It has NO override: every answer it refuses has a values-free form, and the deny
names them. Operator rollback, one box at a time: a file at
core/logs/credential-print-gate-off switches this check (not the xtrace one) off
on that box. It is read only on the deny path.
"""

import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    PASS_RESULT,
    deny_result,
    finish,
    stdin_json_or_approve,
)
from _xtrace_credential_predicate import (  # noqa: E402
    OVERRIDE_TOKEN,
    CheckIncomplete,
    offending,
)
from _credential_print_predicate import prints_secret_values  # noqa: E402

GATE_ID = "xtrace-credential-gate"

try:  # telemetry is best-effort; a logging fault must never break the hook
    from _gate_log import log as _gate_log_write  # noqa: E402
except Exception:  # pragma: no cover - defensive
    def _gate_log_write(*_a, **_k):
        return None


def _search_dirs(project_root, env):
    """Directories a bare script name may resolve against.

    The world tree is an EXTERNAL, user-configured path, so it is read from the
    environment rather than assumed to sit beside the repo. Every credential
    wrapper measured on this deployment lives there, so omitting it would make
    the gate silently inert for the entire real population.
    """
    dirs = [os.path.join(project_root, "core", "scripts")]
    world = env.get("WORLD_PATH") or env.get("MIND_WORLD")
    if world:
        dirs.append(os.path.join(world, "scripts"))
    return dirs


def build_reason(scripts):
    """Compose the deny message, naming the offending script(s) and the three
    safe alternatives guard-2846 already lists."""
    names = ", ".join("'{}'".format(os.path.basename(s)) for s in scripts)
    return (
        "REFUSED: this command runs shell xtrace over {}, which sources the "
        "credential loader.\n\n"
        "WHAT WOULD HAPPEN: xtrace echoes every expanded command to stderr. The "
        "script's environment holds every secret the loader exported, so the "
        "trace prints them in plaintext into a transcript that persists. This "
        "has happened: on 2026-08-16 an agent leaked four provider keys this "
        "way. The redirect that looks protective is not -- a source inside "
        "`$( ... >/dev/null 2>&1 )` leaks identically (measured).\n\n"
        "DIAGNOSE INSTEAD WITH ONE OF THESE (guard-2846):\n"
        "  1. Targeted echoes of variable NAMES, never values -- e.g.\n"
        "     `echo \"AWS_PROFILE=${{AWS_PROFILE:+set}}\"` prints set/unset "
        "without the value.\n"
        "  2. A --dry-run / --help / no-op invocation of the script itself.\n"
        "  3. Read the script. A silent failure is usually a guard clause or an "
        "early return, and reading is faster than tracing.\n\n"
        "If you genuinely need the trace and accept that secrets will be "
        "written to this transcript, prefix the command with an assignment "
        "carrying your reason -- {}=\"why you need it\" -- which is an "
        "INVOCATION. Merely naming the token in a comment does NOT bypass "
        "(g-115-10247). The bypass is recorded.\n"
        "See guard-2846."
    ).format(names, OVERRIDE_TOKEN)


def build_unfinished_reason():
    """The deny for a traced command the check could not finish in its time budget."""
    return (
        "REFUSED: this command runs shell xtrace and the credential check could not finish "
        "in time, so it is refused rather than run unread (guard-2846). Split it "
        "into smaller commands. If you accept that secrets may be written to this "
        "transcript, prefix it with {}=\"why you need it\"."
    ).format(OVERRIDE_TOKEN)


def build_print_reason(what):
    """The deny for the second check: what was refused, then the values-free forms of the same answer."""
    return (
        "REFUSED (guard-6847): this command prints {}. Every secret that selection "
        "matches would be written into this transcript, which persists. Measured on an "
        "11-Body worker fleet: 25 commands of this shape in 3 days, 9 of them printed "
        "secret values -- each was written to read one config value.\n\n"
        "GET THE SAME ANSWER WITHOUT THE VALUES (guard-6847, guard-1563):\n"
        "  1. Names only:  env | cut -d= -f1 | grep -i <word>   (same for a file or "
        "/proc/<pid>/environ in place of env)\n"
        "  2. Exact names: env | grep -E '^(NAME_ONE|NAME_TWO)='   (still refused for a "
        "name holding SECRET, TOKEN, PASSWORD, PRIVATE, CREDENTIAL, AUTH or API_KEY)\n"
        "  3. Presence:    bash core/scripts/env-read.sh has NAME   (one value, inside the "
        "command that consumes it: env-read.sh value NAME)\n"
        "  4. Masked:      ... | sed 's/=.*/=<masked>/'"
    ).format(what)


def _print_check_off(project_root):
    """Operator rollback for the second check on this box (module docstring)."""
    return os.path.exists(os.path.join(project_root, "core", "logs", "credential-print-gate-off"))


def evaluate(payload, env):
    """The gate's verdict for one PreToolUse payload, as hook_helpers.finish takes it ().

    `env` is the environment the verdict is for: PROJECT_ROOT, the world path and every $NAME in a
    traced script's path resolve from it, so a caller answering for another process passes that
    process's environment.
    """
    if not isinstance(payload, dict):
        return PASS_RESULT

    if payload.get("tool_name") != "Bash":
        return PASS_RESULT

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None

    project_root = env.get("PROJECT_ROOT") or str(SCRIPT_DIR.parent.parent)
    search = _search_dirs(project_root, env)
    try:
        scripts = offending(command, project_root, search, env)
    except CheckIncomplete:
        _gate_log_write(
            GATE_ID, "block",
            caller="PreToolUse[Bash]",
            trigger_matched="check-incomplete",
            payload=command,
        )
        return deny_result(build_unfinished_reason())
    if scripts:
        _gate_log_write(
            GATE_ID, "block",
            caller="PreToolUse[Bash]",
            trigger_matched=",".join(Path(s).name for s in scripts),
            payload=command,
        )
        return deny_result(build_reason(scripts))

    printed = prints_secret_values(command)
    if printed and not _print_check_off(project_root):
        _gate_log_write(
            GATE_ID, "block",
            caller="PreToolUse[Bash]",
            trigger_matched="credential-print",
            payload=command,
        )
        return deny_result(build_print_reason(printed))

    # THE OVERRIDE IS THE DECISION MOST WORTH RECORDING, and the deny message
    # above PROMISES it is ("The bypass is recorded"). An unlogged bypass makes
    # that promise false inside a security control, so the record is part of
    # the contract rather than telemetry garnish.
    #
    # `offending` short-circuits on the token, so ask the counterfactual: strip
    # the token and re-run. Only a command that WOULD have been denied is a real
    # bypass -- otherwise every command merely mentioning the token would log.
    if command and OVERRIDE_TOKEN in command:
        try:
            bypassed = offending(command.replace(OVERRIDE_TOKEN, ""), project_root, search, env)
        except CheckIncomplete:  # it would have been refused, so record the bypass
            bypassed = ["check-incomplete"]
        if bypassed:
            _gate_log_write(
                GATE_ID, "override",
                caller="PreToolUse[Bash]",
                trigger_matched=",".join(Path(s).name for s in bypassed),
                payload=command,
                override_reason="{} present in command".format(OVERRIDE_TOKEN),
            )

    # `noop` is deliberately NOT logged. This hook fires on EVERY Bash call, so
    # a noop record per invocation would write thousands of rows a day to buy an
    # invocation denominator nothing here consumes. block and override -- the
    # two decisions that carry security meaning -- are both recorded.
    return PASS_RESULT


def main():
    finish(evaluate(stdin_json_or_approve(), os.environ))


if __name__ == "__main__":
    # except Exception lets SystemExit (raised by approve/finish via
    # sys.exit) propagate cleanly. The catch is only for unexpected bugs in
    # main() - in which case we still fail-open per the docstring contract.
    try:
        main()
    except Exception:
        sys.exit(0)
