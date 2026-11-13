#!/usr/bin/env python3
"""PostToolUse[Bash] hook — iteration-close loop-continuity reminder.

Fires AFTER iteration-close.sh --phase productivity-check OR recurring-close.sh
SUCCESSFULLY completes, injecting a system-reminder into the model's context
that commands Skill(aspirations) args='loop' as the next tool call.

Two independent conditions must BOTH hold before anything is injected:
  (1) a command segment invokes one of the two close scripts
      (_command_invokes_iteration_close — command text), and
  (2) that call actually closed an iteration
      (_close_actually_completed — the ITERATION COMPLETE marker in stdout).
Until 2026-07-31 only (1) was checked, so a rejected flag or a `--help` probe
injected a directive asserting an iteration had closed when none had (g-115-4179).

Background (session 58 alpha-stopping investigation, 2026-04-24):
The Stop hook does not fire reliably when Claude Code ends a turn with a text
message (no tool calls pending). Alpha's runner SID dec15d77 had zero BLOCK
entries in .stop-hook-log despite the loop repeatedly dying with text-terminal
turns. Relying on Stop to enforce the Skill(aspirations) re-entry contract
fails in practice. PostToolUse fires deterministically on every Bash tool call,
so injecting a reminder here guarantees the model sees the iteration-close
contract at the exact moment it's most likely to drift.

SAFETY (matches bash-agent-inject.py): fail open on ANY error. sys.exit(0)
with empty stdout = "no additional context injected" per Claude Code's
PostToolUse hook contract. A broken hook must never kill the iteration.

Output contract: the injected reminder goes into hookSpecificOutput.
additionalContext per Claude Code's PostToolUse format (same channel used by
path-resolution-hook.py for permissionDecision and bash-agent-inject.py for
updatedInput).
"""

import os
import sys
import json
import re

#  / : force utf-8 on stdin/stdout/stderr (covers Windows
# cp1252 fallback when callers bypass the _platform.sh PYTHONIOENCODING=utf-8
# shim). Closes acceptance (4) of  — stdin-ingest sweep.
from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

# : route the AGENTS_PARENT_DIR path segment through the constant
# instead of the literal "agents" (guard-604). project_root still comes from
# the hook env below -- only the segment is constant-routed, so behaviour is
# unchanged. _paths imports os/sys/pathlib only; measured at baseline cost
# (0.01-0.02s, same as `import os,sys`), so the hot-path budget is unaffected.
from _paths import AGENTS_PARENT_DIR  # noqa: E402


REMINDER_TEXT_GENERIC = (
    "<system-reminder>\n"
    "An iteration just closed (iteration-close.sh --phase productivity-check OR "
    "recurring-close.sh completed). Your VERY NEXT tool call MUST be "
    "Skill(aspirations) with args='loop'. Do NOT emit a text summary, do NOT "
    "end with a Bash echo, do NOT write any other tool call first. A terminal "
    "text paragraph or Bash echo here ends the turn without re-entering the "
    "loop and kills the autonomous session. See .claude/rules/return-protocol.md "
    "for the two-case terminal-action rule (sub-skill = Bash; orchestrator at "
    "iteration close = Skill(aspirations)).\n"
    "</system-reminder>"
)

#  (zeta investigation ): on DEEP recurring closes,
# Phase 6 (aspirations-spark) must fire BEFORE Phase 8 state-update. The
# generic reminder above directs Skill(aspirations) only, silently overriding
# recurring-close.sh's outcome-aware stdout imperative (system-reminder wins
# over plain stdout in LLM priority). This second reminder restores the
# spark-first sequence when the OUTCOME=deep marker is present in
# tool_response.stdout. See agents/zeta/reports/
# -posttool-hook-overrides-recurring-imperative-analysis.md.
REMINDER_TEXT_DEEP_RECURRING = (
    "<system-reminder>\n"
    "A deep recurring close just completed (recurring-close.sh OUTCOME=deep). "
    "Your VERY NEXT tool call MUST be Skill(aspirations-spark) — Phase 6 spark "
    "fires on deep closes and is NOT wrapped by recurring-close.sh. AFTER "
    "Phase 6 completes, call Skill(aspirations) with args='loop' to re-enter "
    "the loop. Do NOT emit text or a Bash echo before Skill(aspirations-spark). "
    "See .claude/skills/aspirations/SKILL.md \"Recurring-goal shortcut\" section "
    "and .claude/rules/return-protocol.md.\n"
    "</system-reminder>"
)

# Deadman-aware variants (default since Stage 5, 2026-06-23). When the agent
# is deadman-ON (no deadman-disabled opt-out flag), the terminal is the PAIR
# [ScheduleWakeup THEN Skill], not Skill alone. The Skill-only reminders above
# are emitted ONLY when the agent has opted out. Keeping the hook aligned with
# the close-script stdout pair imperative removes the contradiction that
# produced the arm-without-Skill / split-orphan messiness (the system-reminder
# outranks stdout, so a Skill-only reminder here actively suppressed the arm).
REMINDER_TEXT_GENERIC_DEADMAN = (
    "<system-reminder>\n"
    "An iteration just closed (iteration-close.sh --phase productivity-check OR "
    "recurring-close.sh OUTCOME=routine completed). The deadman-switch is ON "
    "(default), so your terminal response MUST be EXACTLY these TWO batched tool "
    "calls, IN THIS ORDER, in this ONE response:\n"
    "  (1) ScheduleWakeup(prompt=\"<<autonomous-loop-dynamic>>\", delaySeconds=600, noop=false, reason=\"deadman resurrection net\") "
    "— the self-resurrection net (noop and reason are REQUIRED unless stop:true, "
    "or the harness refuses the arm and NO net is set — g-115-10755); MANDATORY, do NOT omit it; THEN\n"
    "  (2) Skill(aspirations) with args='loop' — the primary re-entry and the "
    "LAST call, which continues the loop NOW.\n"
    "Emit BOTH in this single response with NO text before or between them. Do "
    "NOT emit a text summary and do NOT end with a Bash echo — a terminal text "
    "paragraph ends the turn without re-entering the loop and kills the session. "
    "Skill(aspirations) ALONE keeps THIS iteration alive but leaves the NEXT one "
    "unprotected against a silent text-death, so arm the net EVERY iteration. "
    "See .claude/rules/return-protocol.md (deadman terminal-pair) and "
    "schedule-wakeup-correctness.md.\n"
    "</system-reminder>"
)

REMINDER_TEXT_DEEP_RECURRING_DEADMAN = (
    "<system-reminder>\n"
    "A deep recurring close just completed (recurring-close.sh OUTCOME=deep, "
    "deadman-switch ON). Your VERY NEXT tool call MUST be Skill(aspirations-spark) "
    "— Phase 6 spark fires on deep closes and is NOT wrapped by recurring-close.sh. "
    "AFTER Phase 6 completes, re-enter the loop with the deadman PAIR, in this "
    "order and in one response: ScheduleWakeup(prompt=\"<<autonomous-loop-dynamic>>\", "
    "delaySeconds=600, noop=false, reason=\"deadman resurrection net\") THEN Skill(aspirations) with args='loop'. Do NOT emit text "
    "or a Bash echo before Skill(aspirations-spark). See "
    ".claude/skills/aspirations/SKILL.md \"Recurring-goal shortcut\" section and "
    ".claude/rules/return-protocol.md.\n"
    "</system-reminder>"
)

# Marker emitted by recurring-close.sh:692-694 when OUTCOME=deep. The literal
# uses an em-dash (U+2014) between "OUTCOME=deep" and "NEXT ACTION REQUIRED"
# — NOT a double-hyphen. The pattern below matches by anchoring on the two
# stable phrases and accepting any separator between them, so future drift
# in the dash style (em-dash → double-hyphen → en-dash, etc.) does not
# silently degrade the deep-recurring branch back to generic. /verify-
# learning sq-018 still pins the literal on the producer side so a
# producer-side typo is caught at verification time.
_DEEP_RECURRING_RE = re.compile(
    r"\[recurring-close\]\s+OUTCOME=deep\s*[—\-]+\s*NEXT ACTION REQUIRED"
)


def _is_deep_recurring_close(tool_response) -> bool:
    """True iff tool_response.stdout contains the recurring-close.sh OUTCOME=deep marker.

    Fail-open: any unexpected shape (None, non-dict, missing stdout, non-str
    stdout) yields False. The generic reminder fires instead — never crashes.

    Note this fail-open answers WHICH reminder to emit (deep vs generic). It is
    a different question from WHETHER to emit one at all, which
    `_close_actually_completed` below answers with the opposite default. Both
    are correct; conflating them is what produced the false-fire class.
    """
    if not isinstance(tool_response, dict):
        return False
    stdout = tool_response.get("stdout")
    if not isinstance(stdout, str):
        return False
    return _DEEP_RECURRING_RE.search(stdout) is not None


# : recurring-close.sh prints an INTERVAL MOVED review when this close's
# own tuner (auto-extend / auto-contract) moved the goal's persisted
# interval_hours, and points its NEXT ACTION line at it. Every reminder above
# outranks that stdout and says "VERY NEXT tool call MUST be ...", which would
# forbid the review's restore call on the one path this hook fires on, so the
# reminder is PREFIXED, never replaced, when the review printed. Anchored like the
# markers here: the producer tag, then only a non-word run (the warning sign)
# before the phrase, so the review's Q1/Q2/Restore lines never match, only its
# headline.
_INTERVAL_REVIEW_RE = re.compile(r"\[recurring-close\][^\w\n]*INTERVAL MOVED")

INTERVAL_REVIEW_PREFIX = (
    "FIRST settle the INTERVAL MOVED review in the close output above: an "
    "automated tuner just moved this goal's interval_hours. Answer its questions. "
    "If it says restore, run the restore command it prints (and set "
    "interval_pinned_by if its Q1 says so); those are the ONLY calls allowed "
    "ahead of the directive below, and its 'VERY NEXT' means next after them. If "
    "the tuner was right, change nothing. THEN:\n"
)


# Success marker — the TERMINAL line BOTH closers emit, and the only evidence
# available in the hook payload that an iteration actually closed:
#   iteration-close.sh:2462   [iteration-close] ═══ ITERATION COMPLETE ═══
#   recurring-close.sh:1009   [recurring-close] ═══ ITERATION COMPLETE ═══
# The box-drawing rule (U+2550) is matched permissively for the same reason
# _DEEP_RECURRING_RE tolerates dash drift: anchor on the two STABLE literals
# (the bracketed producer tag and the phrase) and accept any non-word run
# between them, so a cosmetic change to the rule characters cannot silently
# re-open the false-fire. `[^\w\n]*` excludes newlines, so the tag on one line
# cannot pair with the phrase on another.
#
# The marker is deliberately NOT anchored at column 0 (). An anchored
# gate was weighed and rejected: 91 of the 359 genuine-fire commands in the
# replay kit run `grep -n` over the close's own log and name this banner, so the
# marker reaches stdout behind a `NNN:` prefix and an anchored gate would drop
# every one of those real closes. The false fire this gate once let through (a
# `grep -n` over the close script's SOURCE, whose banner line carries the same
# words) is refused by the COMMAND gate below instead, because a quoted
# alternation is not a statement that invokes a close. Pinned both ways by
# test_recorded_grep_of_the_close_script_source_injects_nothing and
# test_close_whose_stdout_is_a_grep_n_of_its_own_log_still_fires.
_ITERATION_COMPLETE_RE = re.compile(
    r"\[(?:iteration|recurring)-close\][^\w\n]*ITERATION COMPLETE"
)


def _close_actually_completed(tool_response) -> bool:
    """True iff tool_response.stdout carries the terminal ITERATION COMPLETE
    marker that both close scripts emit on success.

    Deliberately NOT fail-open: any unexpected shape (None, non-dict, missing
    stdout, non-str stdout) yields False, so NO reminder is injected. See the
    OUTCOME GATE comment in main() for why that asymmetry is the safe direction
    for this particular question.
    """
    if not isinstance(tool_response, dict):
        return False
    stdout = tool_response.get("stdout")
    if not isinstance(stdout, str):
        return False
    return _ITERATION_COMPLETE_RE.search(stdout) is not None


# Terminal-script match is two-layered:
#
#   Layer 1 — statement split on `[;&|]+` OUTSIDE quotes. PreToolUse.Bash
#   (bash-agent-inject.py) rewrites every command to prepend `export PATH="...";
#   export MIND_AGENT=...; export MIND_SID=...; ` — so the actual invocation
#   sits at statement-N, not at start-of-command. Without the split, an anchored
#   regex over the whole string would never match in production. The split used
#   to be quote-blind (): a quoted grep alternation over a close
#   script was cut into fragments and one fragment started with the script, so a
#   plain grep injected the "an iteration just closed" directive (2 of 359
#   recorded injections). `_statement_segments` is a left-to-right scanner
#   (guard-1989: never a quote-count parity) that drops heredoc bodies only when
#   their terminator line exists and recurses into `bash -c '...'` strings. A scan
#   it cannot trust (a quote or a heredoc left open) falls back to the plain
#   `[;&|]+` split, so tracker confusion can only reproduce the old verdict and
#   never lose a real close.
#
#   Layer 2 — anchored per-statement regex. Each statement must start (after
#   optional whitespace + zero-or-more env-var assignments, whose values may be
#   quoted, + optional `bash`) with the target script. Anchoring rejects
#   substrings embedded in `echo` arguments, `grep` patterns, `cat` targets, etc.
#
# CRITICAL — DO NOT "simplify" to a single un-anchored `re.search` over the
# full command. That would re-introduce two incidents at once:
#   (1) false positives on echo/grep/cat arguments that happen to contain the
#       script name (observed 2026-04-24 during this hook's own test run);
#   (2) un-anchored match of the runtime `export X=Y; ... bash script.sh` form
#       would succeed for the wrong reason — it'd match "bash script.sh"
#       deep inside the command rather than proving that segment IS the
#       invocation.
# Both were considered and rejected. Keep the segment-split + anchored match.
# One shell word: plain characters, backslash escapes, and whole quoted strings, in any
# mix (`"$D"/run`, `'it'\''s'`). A quote that never closes inside the statement is NOT a
# word: that is what an old quote-blind split left behind (`OUTCOME="` ahead of the script).
_ENV_VALUE = r"""(?:[^\s"'\\]|\\.|"[^"]*"|'[^']*')+"""
_CMD_PREFIX = r"^\s*(?:[A-Z_][A-Z0-9_]*=" + _ENV_VALUE + r"\s+)*(?:bash\s+)?(?:\S*/)?"

ITER_CLOSE_RE = re.compile(
    _CMD_PREFIX + r"iteration-close\.sh\s+(?:[^|&;]*?\s+)?--phase\s+productivity-check\b"
)
RECURRING_CLOSE_RE = re.compile(
    _CMD_PREFIX + r"recurring-close\.sh(?:\s|$)"
)
_SEGMENT_SEP_RE = re.compile(r"[;&|]+")


# Heredoc operator: `<<WORD`, `<<-WORD`, `<<'WORD'`, `<<"WORD"`, `<<\WORD` (the caller
# excludes the here-string `<<<`). Groups: 1 = `-` (tabs stripped from the terminator
# line), 2 / 3 = quoted delimiter, 4 = bare delimiter.
_HEREDOC_OP_RE = re.compile(
    r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([A-Za-z_][A-Za-z0-9_]*))"
)

# `bash -c '...'` / `sh -lc "..."` as a statement's command, optionally behind env
# assignments and the wrappers agents put in front of it (`(nohup env VAR=1 bash -c
# '...')`). What follows a match is the opening quote of the command string.
_SHELL_C_RE = re.compile(
    r"^[\s(]*(?:(?:nohup|exec|time|setsid|command|env|sudo|nice|ionice|timeout|stdbuf)\s+"
    r"(?:-\S+\s+|\d\S*\s+)*|[A-Z_][A-Z0-9_]*=" + _ENV_VALUE + r"\s+)*"
    r"(?:\S*/)?(?:ba|z|da)?sh\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*c\s+(?=['\"])"
)
_MAX_SHELL_C_DEPTH = 2


def _statement_segments(command: str):
    """Split `command` into statements on `;` / `&` / `|` runs that sit OUTSIDE quotes,
    with heredoc bodies dropped. Returns None when the scan cannot be trusted (a quote
    or a heredoc operator left open), so the caller can fall back to the plain split."""
    n = len(command)
    segments = []
    buf = []
    heredocs = []  # (terminator, tabs-stripped) awaiting a body, in operator order
    i = 0
    while i < n:
        ch = command[i]
        if ch == "\\":
            buf.append(command[i:i + 2])
            i += 2
        elif ch == "'":
            j = command.find("'", i + 1)
            if j < 0:
                return None
            buf.append(command[i:j + 1])
            i = j + 1
        elif ch == '"':
            j = i + 1
            while j < n and command[j] != '"':
                j += 2 if command[j] == "\\" else 1
            if j >= n:
                return None
            buf.append(command[i:j + 1])
            i = j + 1
        elif ch == "\n" and heredocs:
            buf.append(ch)
            i += 1
            for terminator, strip_tabs in heredocs:
                while True:  # skip body lines up to and including the terminator line
                    if i >= n:
                        return None
                    eol = command.find("\n", i)
                    line = command[i:] if eol < 0 else command[i:eol]
                    i = n if eol < 0 else eol + 1
                    if (line.lstrip("\t") if strip_tabs else line) == terminator:
                        break
            heredocs = []
        elif command.startswith("<<<", i):  # here-string: its word is not a delimiter
            buf.append("<<<")
            i += 3
        elif command.startswith("<<", i):
            m = _HEREDOC_OP_RE.match(command, i)
            if m:
                heredocs.append((m.group(2) or m.group(3) or m.group(4), bool(m.group(1))))
                buf.append(m.group(0))
                i = m.end()
            else:
                buf.append(ch)
                i += 1
        elif ch in ";&|":
            segments.append("".join(buf))
            buf = []
            while i < n and command[i] in ";&|":
                i += 1
        else:
            buf.append(ch)
            i += 1
    if heredocs:
        return None
    segments.append("".join(buf))
    return segments


def _shell_c_argument(segment: str):
    """The command string a statement hands to `bash -c` / `sh -c` (through env and
    wrapper words), else None."""
    m = _SHELL_C_RE.match(segment)
    if not m:
        return None
    start = m.end()
    if segment[start] == "'":
        end = segment.find("'", start + 1)
        return segment[start + 1:end] if end >= 0 else None
    end = start + 1
    while end < len(segment) and segment[end] != '"':
        end += 2 if segment[end] == "\\" else 1
    if end >= len(segment):
        return None
    return re.sub(r'\\(["\\$`])', r"\1", segment[start + 1:end])


def _command_invokes_iteration_close(command: str, _depth: int = 0) -> bool:
    """True iff any statement of `command` invokes iteration-close.sh productivity-check
    or recurring-close.sh as a standalone command. Statements are split on shell command
    separators (`;`, `&&`, `||`, `|`) outside quotes, heredoc bodies are skipped, and a
    `bash -c '...'` string is searched the same way — not a full shell parser, but
    sufficient for the invocation patterns iteration-close scripts appear in. Both regexes
    need the script's literal name, so a command without it cannot match (and skips the scan)."""
    if "iteration-close.sh" not in command and "recurring-close.sh" not in command:
        return False
    segments = _statement_segments(command)
    if segments is None:
        segments = _SEGMENT_SEP_RE.split(command)
    for segment in segments:
        if ITER_CLOSE_RE.match(segment) or RECURRING_CLOSE_RE.match(segment):
            return True
        if _depth < _MAX_SHELL_C_DEPTH:
            inner = _shell_c_argument(segment)
            if inner is not None and _command_invokes_iteration_close(inner, _depth + 1):
                return True
    return False


def _read_stdin_with_timeout(timeout_s=None):
    """Read the hook event JSON from stdin without blocking forever (guard-664).

    This is a PostToolUse[Bash] hook: Claude Code pipes the event JSON and
    normally closes the write-end, so EOF arrives in << timeout_s and the read
    completes immediately. But if the hook is orphaned with the stdin pipe's
    write-end held open by an inherited handle (a detached parent or a
    long-lived sibling process), a bare `json.load(sys.stdin)` blocks
    INDEFINITELY -- the mechanism behind the 343h-alive pid-28404 orphan
    (g-115-1382): launched 2026-05-26T17:17:50, flagged by stale-jobs-scan at
    343h, never terminated. guard-664's daemon-thread + join() deadline
    degrades that hang to "no event read -> exit 0 (no injection)" instead of a
    multi-day orphan. select()/signal.alarm do NOT work on Windows pipes; a
    daemon thread does. Mirrors experience.py _read_optional_stdin.

    Returns "" on a tty or on timeout. Tunable via
    ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S (default 10s) -- far above any real
    piped delivery (EOF in ms), far below the orphan hang.
    """
    if sys.stdin.isatty():
        return ""
    if timeout_s is None:
        try:
            timeout_s = float(
                os.environ.get("ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S", "10")
            )
        except (ValueError, TypeError):
            timeout_s = 10.0
    import threading

    box = {"data": "", "done": False}

    def _reader():
        try:
            box["data"] = sys.stdin.read()
        except Exception:
            pass
        finally:
            box["done"] = True

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    t.join(timeout_s)
    if not box["done"]:
        # stdin never reached EOF -- orphaned/inherited pipe. Fail open: no
        # reminder injected this turn (Stop hook + return-protocol discipline
        # are the backstops), but the process EXITS instead of becoming a
        # multi-day orphan ().
        return ""
    return box["data"]


def main():
    raw = _read_stdin_with_timeout()
    if not raw:
        # tty, empty stdin, or stdin never reached EOF (orphaned pipe) -> fail
        # open with no injection rather than hang forever ().
        sys.exit(0)
    try:
        data = json.loads(raw)
    except Exception:
        sys.exit(0)

    if data.get("tool_name") != "Bash":
        sys.exit(0)

    tool_input = data.get("tool_input") or {}
    command = tool_input.get("command") or ""
    if not command:
        sys.exit(0)

    if not _command_invokes_iteration_close(command):
        sys.exit(0)

    # OUTCOME GATE (). The command text proves an INVOCATION, never a
    # successful CLOSE. Both closers reject bad input at several early exits —
    # usage error, invalid outcome-class, invalid --source — and a `--help`
    # probe closes nothing at all; every one of those matched the regex above
    # and still injected a maximally-imperative "an iteration just closed"
    # reminder. An agent that obeys it mid-goal abandons the in-flight work and
    # re-enters the loop on a false premise, leaving the goal claimed and
    # in-progress. Observed 2026-07-31 during : `recurring-close.sh
    # --help` was rejected, printed no ITERATION COMPLETE, closed nothing, and
    # the full deadman-pair directive fired anyway. guard-1118 and guard-1162
    # are the Layer-A compensations this gate makes unnecessary.
    #
    # THE DIRECTION IS DELIBERATE: no evidence of a close -> DO NOT FIRE. That
    # inverts this file's usual fail-open, and the asymmetry is the whole point.
    # A FALSE fire tells the agent to abandon live work; a MISSED fire is caught
    # by the Stop hook, return-protocol discipline, and the
    # pending_phase_6_spark sentinel. Failing quiet is the safe direction for
    # THIS question. Known and accepted consequence: a close whose stdout the
    # harness does not deliver to the hook (a run backgrounded past the Bash
    # timeout) no longer fires the reminder — precisely the case
    # aspirations/SKILL.md Phase -0.5c.2's sentinel already backstops.
    tool_response = data.get("tool_response")
    if not _close_actually_completed(tool_response):
        sys.exit(0)

    # Mode gate: the Skill(aspirations) imperative only applies to the runner
    # session of an agent in RUNNING + autonomous. Three cuts, in order:
    #   (a) session_id + PROJECT_ROOT present,
    #   (b) .active-agent-<sid> binding exists and resolves to an agent name,
    #   (c) agent-state=RUNNING, agent-mode=autonomous,
    #   (d) running-session-id matches THIS session_id (runner, not observer).
    # CRITICAL — (d) is NOT optional. agent-state/agent-mode reflect the
    # RUNNER's values; an observer session (reader/assistant started while
    # the agent is RUNNING per CLAUDE.md "observer session") would pass (c)
    # but MUST NOT be told to call Skill(aspirations) — that violates the
    # control-command boundary (user-interaction.md: "Claude MUST NOT invoke
    # boot or start the aspirations loop without RUNNING state and autonomous
    # mode"). Omitting (d) would make observer terminals get hectored with
    # Skill(aspirations) reminders every time the user manually probes
    # iteration-close.sh.
    session_id = data.get("session_id", "") or ""
    project_root = os.environ.get("PROJECT_ROOT", "")
    if not session_id or not project_root:
        sys.exit(0)

    # Path-traversal defense on session_id before joining it into a filesystem
    # path. Same defense posture as stop-hook.sh and path-resolution-hook.py.
    if any(c in session_id for c in ("/", "\\", "\n", "\r", " ")) or ".." in session_id:
        sys.exit(0)

    # Phase 2.6 binding (preferred): agents/<name>/sessions/<SID>/binding.yaml.
    # The directory parent IS the agent name. Glob via os.listdir to avoid
    # PyYAML dependency in this hot-path hook. Without this check, /start
    # --retire-legacy retires the .active-agent-<SID> file and this hook
    # silently exits — leaving the Skill(aspirations) Return Protocol nudge
    # un-fired for every Phase 2.6 session. Matches stop-hook.sh fix
    # (ff6e71c6) + recovery-gate.sh / stop-failure-hook.sh fix (938ca231).
    agent = ""
    agents_parent = os.path.join(project_root, AGENTS_PARENT_DIR)
    if os.path.isdir(agents_parent):
        try:
            for candidate_agent in os.listdir(agents_parent):
                binding_p26 = os.path.join(
                    agents_parent, candidate_agent, "sessions", session_id, "binding.yaml"
                )
                if os.path.isfile(binding_p26):
                    agent = candidate_agent
                    break
        except OSError:
            pass
    # Legacy fallback: pre-Phase-2.6 .active-agent-<SID> file at PROJECT_ROOT.
    if not agent:
        binding_path = os.path.join(project_root, f".active-agent-{session_id}")
        try:
            with open(binding_path, "r", encoding="utf-8") as fh:
                agent = fh.read().strip()
        except Exception:
            sys.exit(0)
    if not agent:
        sys.exit(0)

    # Phase 2.5.D: agent dirs live under agents/ parent — was previously
    # os.path.join(project_root, agent, "session") which resolved to a
    # non-existent path on disk → every read below failed → reminder
    # silently suppressed.
    session_dir = os.path.join(project_root, AGENTS_PARENT_DIR, agent, "session")
    try:
        with open(os.path.join(session_dir, "agent-state"), "r", encoding="utf-8") as fh:
            state = fh.read().strip()
        with open(os.path.join(session_dir, "agent-mode"), "r", encoding="utf-8") as fh:
            mode = fh.read().strip()
        with open(os.path.join(session_dir, "running-session-id"), "r", encoding="utf-8") as fh:
            running_sid = fh.read().strip()
    except Exception:
        sys.exit(0)

    if state != "RUNNING" or mode != "autonomous":
        sys.exit(0)
    if running_sid != session_id:
        # Observer session — not the runner. Skill(aspirations) not applicable.
        sys.exit(0)

    # Pick reminder text by inspecting tool_response.stdout for the deep
    # recurring marker. Generic reminder is the default — applies to
    # iteration-close.sh productivity-check AND to OUTCOME=routine recurring
    # closes. `tool_response` was already read and outcome-gated above, so by
    # here a close is PROVEN to have completed; the only open question is which
    # reminder text fits it.
    # Deadman-aware (default-ON since Stage 5): emit the terminal-PAIR reminder
    # unless this agent opted out via a deadman-disabled flag — same flag the
    # close scripts gate on. Without this, the Skill-only reminder (which
    # outranks the close-script stdout pair imperative) suppressed the arm.
    deadman_on = not os.path.isfile(os.path.join(session_dir, "deadman-disabled"))
    if _is_deep_recurring_close(tool_response):
        reminder_text = (REMINDER_TEXT_DEEP_RECURRING_DEADMAN if deadman_on
                         else REMINDER_TEXT_DEEP_RECURRING)
    else:
        reminder_text = (REMINDER_TEXT_GENERIC_DEADMAN if deadman_on
                         else REMINDER_TEXT_GENERIC)
    # The outcome gate above already proved tool_response is a dict whose stdout
    # is a str, so this read cannot raise.
    if _INTERVAL_REVIEW_RE.search(tool_response["stdout"]):
        reminder_text = reminder_text.replace(
            "<system-reminder>\n", "<system-reminder>\n" + INTERVAL_REVIEW_PREFIX, 1)

    # Inject the imperative as additionalContext. The model sees this in its
    # next turn's context window alongside the tool output, so ignoring it
    # requires actively overriding an explicit <system-reminder> — which is
    # much rarer than forgetting an implicit contract.
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": reminder_text,
        }
    }
    print(json.dumps(payload))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Catch-all fail-open: any unexpected error -> no injection.
        pass
    sys.exit(0)
