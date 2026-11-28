"""Predicate for the close-path advisory: is this tool call READING the close machinery's source?

THE CLASS. A worker Body that cannot tell how to close its own goal (a remaining outcome waits on someone else,
or a close was refused) reads the close gates' source to work it out, and can stay there for hours. Measured on
eleven worker Bodies over the 48 h to 2026-11-23T16:55Z: 277 such reads, and 21 Body-hours with five or more an
hour. One Body held its goal 15 h, the last ~4.7 h (about 220 calls) spent working out how to close while the
goal's remaining outcome waited on a partner's reading; another spent ~4 h on the gates after its close was refused.
The exits it was looking for are already written down (worker-loop Phase 4a, and the refusal's own remedy line);
what was missing is the pointer at the moment of the first read. close-path-advisory-gate.py gives it then.

WHAT COUNTS. A Bash call with a command segment whose verb is a text reader (sed, grep, cat, head, tail, awk, ...)
and which names one of CLOSE_FILES, or a Read or Grep call whose path names one. RUNNING a gate never counts
(bash iteration-close.sh --phase verify, py -3 closure-evidence-gate.py ...): only reading its text does.

Stdlib only: the hook imports this on its per-call path.
"""

import os
import re
import shlex
import time

# The close machinery a worker meets on its way to a close. A path that names one of these is a read of it.
# recurring-close.sh joined 2026-11-26: over the 24 h to 19:41Z the eleven worker Bodies read its source 25 times
# with no pointer, and the two that ran it instead of the Phase 4a close read it 23 of those times.
CLOSE_FILES = re.compile(
    r"gates/closure_evidence\.py|closure-evidence-gate\.py|closure-evidence-write\.sh"
    r"|gates/residual_work\.py|verify-preflight\.(?:py|sh)|iteration-close\.sh|recurring-close\.sh"
    r"|aspirations-verify/SKILL\.md")

# Commands that print a file's text. A segment led by one of these and naming a close file reads its source.
READERS = frozenset(("sed", "grep", "egrep", "fgrep", "rg", "cat", "head", "tail", "awk",
                     "less", "more", "nl", "wc", "cut", "bat"))

# Tokens that end one command and start the next (shlex with punctuation_chars yields them whole).
SEPARATORS = frozenset((";", ";;", "&&", "||", "|", "&", "(", ")", "|&"))

# A redirection that writes, or a here-document: nothing after it in the segment is a file being read.
WRITE_REDIRECTS = frozenset((">", ">>", ">|", "&>", "&>>", ">&", "<<", "<<<", "<<-"))

_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_LINE_VERB = re.compile(r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*([A-Za-z0-9_.-]+)")

BASH_NAMES = frozenset((None, "Bash", "bash"))
PATH_TOOLS = frozenset(("Read", "read_file", "Grep", "grep"))

# One emission per box per QUIET_S: the pointer is for the first read of a spell, not every read in it.
QUIET_S = 1200
STAMP_ENV = "CLOSE_PATH_ADVISORY_STAMP"

# The table and its check lead: over the 24 h to 2026-11-27T08:19Z the eleven worker Bodies read the close sources
# 394 times, every spell of five or more for an unrelated goal, and 15 of those 25 spells came with no pre-flight run
# in the hour before; the reads searched for the table's rows (narrative, summary, OUTCOME, outcome_note).
ADVISORY = (
    "[close-path advisory] Closing your own goal never needs the close gates' source. "
    "Your evidence table goes in your Phase 3.9 narrative file, one row per verification outcome: "
    "`OUTCOME <n>: MET — <measured value>. Source: <command + output | path | sha | the two timestamps>` or "
    "`OUTCOME <n>: NOT MET — <what is missing>; deferred to <goal-id>`. To check it, run: "
    "bash core/scripts/verify-preflight.sh --goal <goal-id> --source <world|agent> --summary-file <that file> "
    "(it names every failing row and its fix). "
    "A refused close prints its remedy in its last lines: run that, then re-run the same close. "
    "A worker Body closes a recurring goal through the same worker-loop Phase 4a call (iteration-close.sh "
    "--phase verify --status completed): it counts the occurrence and prints CLOSE LANDED, and the goal reads "
    "pending again by design, so do not re-run it. recurring-close.sh is the reducer's close. "
    "An outcome that waits on someone or something else (a review, a deploy, a partner's reading, a date) "
    "is a release, not a close. The recipe is one paragraph of the worker-loop skill, not of the close gates "
    "or aspirations-verify; print it from the repo root with: "
    "grep -n -A14 'DID NOT FINISH' .claude/skills/worker-loop/SKILL.md "
    "(aspirations-release.sh with --reason-kind not-due, and the precondition_unmet defer in the same step). "
    "Close completed only when every outcome is MET, or its NOT MET row says 'deferred to <goal-id>' "
    "naming a live goal that carries it."
)

# A compaction erases what a Body's reads of the close scripts found, so it reads the same lines again, and the
# first-read pointer above does not stop it (measured 2026-11-24 on one worker Body: about 60 reads over 8 h, 19
# advisories seen, not one run of the close). From ESCALATE_READS reads within ESCALATE_WINDOW_S on this box, an
# emission says how many and that a refused close loses nothing. The reads log keeps the newest READS_KEEP reads.
ESCALATE_READS = 5
ESCALATE_WINDOW_S = 3600
READS_KEEP = 100

ESCALATED = (
    "[close-path advisory] This box has read the close scripts' source {n} times in the last hour. A compaction "
    "erases what those reads found, so reading again repeats them. To check your evidence table, run: "
    "bash core/scripts/verify-preflight.sh --goal <goal-id> --source <world|agent> --summary-file <your Phase 3.9 "
    "narrative file>. The close is its own check: run the Phase 4a "
    "close now. A refused close writes no status, the goal stays open, and its last lines name the remedy: do "
    "that, then run the same close again. An outcome that waits on someone or something else (a review, a deploy, "
    "a partner's reading, a date) is a release, not a close: "
    "grep -n -A14 'DID NOT FINISH' .claude/skills/worker-loop/SKILL.md"
)


def _segments(command):
    """The command's simple commands as token lists, quotes respected. Raises ValueError on unbalanced quotes."""
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    segment = []
    for token in lexer:
        if token in SEPARATORS:
            if segment:
                yield segment
            segment = []
        else:
            segment.append(token)
    if segment:
        yield segment


def _segment_reads_close_file(tokens):
    words = list(tokens)
    while words and _ASSIGNMENT.match(words[0]):
        words.pop(0)
    if not words or os.path.basename(words[0]) not in READERS:
        return None
    for word in words[1:]:
        if word in WRITE_REDIRECTS:
            return None
        hit = CLOSE_FILES.search(word)
        if hit:
            return hit.group(0)
    return None


def _command_reads_close_file(command):
    try:
        for tokens in _segments(command):
            hit = _segment_reads_close_file(tokens)
            if hit:
                return hit
        return None
    except ValueError:
        pass
    # Unbalanced quotes (a here-document body with an apostrophe, say): judge each line on its own.
    for line in command.splitlines():
        verb = _LINE_VERB.match(line)
        if verb and os.path.basename(verb.group(1)) in READERS:
            hit = CLOSE_FILES.search(line)
            if hit:
                return hit.group(0)
    return None


def detect(tool_name, tool_input):
    """The close file this call reads, or None."""
    if not isinstance(tool_input, dict):
        return None
    if tool_name in BASH_NAMES:
        command = tool_input.get("command")
        if not isinstance(command, str) or not command:
            return None
        return _command_reads_close_file(command)
    if tool_name in PATH_TOOLS:
        for key in ("file_path", "path"):
            value = tool_input.get(key)
            if isinstance(value, str):
                hit = CLOSE_FILES.search(value.replace("\\", "/"))
                if hit:
                    return hit.group(0)
    return None


def stamp_path(project_root):
    return os.environ.get(STAMP_ENV) or os.path.join(
        project_root, "core", "logs", "hook-fires", "close-path-advisory.emitted")


def due(stamp, now=None):
    """True when no emission is recorded within QUIET_S (a stamp from the future counts as none)."""
    try:
        age = (time.time() if now is None else now) - os.path.getmtime(stamp)
    except OSError:
        return True
    return age >= QUIET_S or age < 0


def record(stamp, file_hit, now=None):
    """Append one line per emission: the stamp's mtime is the rate limit, its line count the fire count."""
    os.makedirs(os.path.dirname(stamp), exist_ok=True)
    moment = time.gmtime(time.time() if now is None else now)
    with open(stamp, "a", encoding="utf-8") as handle:
        handle.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S", moment), file_hit))


def reads_path(stamp):
    """The reads log beside the stamp: one line per read, emitted or not."""
    return os.path.splitext(stamp)[0] + ".reads"


def note_read(path, file_hit, now=None):
    """Log this read, keep the newest READS_KEEP, and return how many fall within ESCALATE_WINDOW_S, this one
    included (a line from the future counts as none)."""
    now = time.time() if now is None else now
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        lines = []
    lines = (lines + ["%d %s" % (now, file_hit)])[-READS_KEEP:]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    recent = 0
    for line in lines:
        try:
            recent += 0 <= now - float(line.split(" ", 1)[0]) < ESCALATE_WINDOW_S
        except ValueError:
            continue
    return recent


def advisory_text(recent):
    """ADVISORY, or ESCALATED with the count once `recent` reaches ESCALATE_READS."""
    return ESCALATED.format(n=recent) if recent >= ESCALATE_READS else ADVISORY
