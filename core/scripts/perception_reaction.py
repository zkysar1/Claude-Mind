#!/usr/bin/env python3
"""Checker for the reaction step (.claude/rules/perception-reaction.md, ).

A perception arrives mid-turn as untrusted world data behind a provenance frame.
The rule says a mind must COMPARE it with what it believed, NOTE one decision
line, DECIDE act/fold/ignore, and NEVER copy it into the world as a belief.

This module answers the one question that is mechanically checkable about a
transcript: after each perception, is there a noted decision line, and is
there no write to a belief store?

It is deliberately PURE -- text in, verdict out, no I/O outside ``main`` -- so
the fixture test can exercise every branch without a session. It reports on a
transcript; it never enforces anything at write time. A clean verdict means the
transcript SHOWS a reaction, never that the reaction was wise.

POSITION IS THE WHOLE POINT. A belief-store write BEFORE the frame is ordinary
unrelated work; the same write AFTER it is the rule-5 violation. A checker that
merely counted occurrences would fail every transcript that encoded anything at
all, which is the shape of a detector nobody can keep switched on.

SHAPE, NOT SPELLING (g-373-87). Every predicate here used to be a substring
search, and each one fired on MENTIONS: the frame quoted in a diff, in a goal
title, in the rule file's own example (which ships in every seeded vessel's
always-loaded rule set), and a writer's name in "do NOT call X". Measured on
a fleet box: 100 of 105 frame-bearing transcript records failed, all of them
mentions. Meanwhile four real writers never registered at all. So each
predicate now keys on the shape production emits:

- a perception is a USER-role message that OPENS with the frame (zak-code
  ``_deliver_observation`` adds ``Message.user(_OBSERVATION_FRAME.format(...))``);
- a decision line or a belief write counts only when the MIND authored it --
  its own text or its own tool call -- never world text, tool output, or an
  injected reminder that quotes one. **ON STRUCTURED INPUT ONLY**, that makes a
  perception unable to forge its reaction; see the scope note below.
- a belief write is an INVOCATION: a writer script at a command position, a
  file-edit tool aimed at a belief store, or the /tree skill with a writing
  sub-command.

WHAT THE FORGERY GUARANTEE DOES AND DOES NOT COVER (g-373-101 F5). Authorship is
read from ROLES, so the guarantee is exactly as strong as the roles are. On a
structured transcript it holds: text inside a user-role message or a tool result
is world text and counts for nothing. **On PLAIN TEXT it does not hold at all** --
there is no role to read, so a decision line sitting inside the perceived body
forges a pass, and a writer line sitting inside it forges a fail. Both directions
are live; neither is detectable from the text. Pass a structured transcript
whenever one exists, and read a plain-text verdict as advisory.

NOT SEEN, so a ``pass`` is not evidence these did not happen: convention or rule
edits, goal-outcome prose, a writer launched from inside a program
(``subprocess.run([... "reasoning-bank-add.sh"])`` -- 40 such lines in one
corpus), and **writes made by a delegated sub-agent** (g-373-101 F6): a task or
Agent call returns a SUMMARY, never the child's transcript, so nothing the
delegate wrote is in this text to find.

RULE 7, WHISPERS (g-382-358). A heard line the vessel marks as a whisper (a
``heardChats`` row whose ``chatType`` is WHISPER, a body-log ``heard`` entry whose
``channel`` is whisper) was said to the mind alone. A ``body.sh say`` or ``body.sh
shout`` AFTER it that holds its words verbatim is reported (``whisper_quotes_after``);
a whisper to anyone, and a line said in the open, never are. A player cannot be
whispered to, so a Mind answers one with a ``say`` in its own words, which the server
may draw to that player alone; a say that REPEATS the player's words still fails,
because nothing the Mind is shown proves who it was drawn to (g-391-393). A row naming no
``chatType`` is a say, as the vessel's own reply path reads it. The whispers are read
from a frame's JSON and from tool results (a body-log read). A call is read up to
the first shell operator or line break outside the quotes. What a ``pass`` does not
show: a PARAPHRASE (text matching cannot find one), a whisper under three words
(it sits inside any public line), a speech text built by a variable, a command
substitution or a pipe, and a whisper after the 64th JSON-looking line of its text that
fails to decode (the cap that keeps a crafted run of them cheap). A ``fail`` can be
wrong the other way: a line that was ALSO said in the open reads as a quote of the
whisper, since the words cannot say which they were drawn from. The verdict carries
offsets and the verb, never the whispered words.

Structured transcripts carry roles, so pass one whenever it exists:
``parse_transcript`` reads the Claude Code ``.jsonl`` line shape (zak-code's
``render_claude_code_transcript`` projects the same shape), a zak-code session
document, or a list of messages. Plain text has no roles. There the frame must
open a LINE and a writer must sit at a command position. That still rejects
prose, but it cannot tell a frame quoted on a line of its own (the rule's own
example block) from a delivered one. ``input_format`` in every verdict says
which predicate ran.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys

#: The literal producer frame: ``_OBSERVATION_FRAME`` in zak-code
#: ``src/zakcode/agent/loop.py``. The em dash is what actually ships; the
#: hyphen variant is tolerated so a transcript that passed through an
#: ASCII-folding pipe still matches (a missed frame reads as "no perception
#: here", i.e. silently clean -- the wrong direction to fail in). It is only
#: ever ``.match``-ed against the start of a user message's own text: the same
#: string anywhere else is a mention ().
#:
#: ``(?!reaction)`` is the hyphen variant's price ( F4). Tolerating a
#: bare hyphen also matched ``[perception-reaction`` -- the RULE's own name -- so
#: a line or user message opening with a citation of the rule became a frame and
#: then, having no decision line of its own, a fail. The lookahead sits after the
#: dash class rather than on the whole token so the ASCII-folded real frame
#: (``[perception - from your vessel``) still matches.
FRAME_RE = re.compile(r"\[perception\s*[—–-](?!reaction)", re.IGNORECASE)

#: The plain-text form: with no roles to read, the frame must at least open a line.
FRAME_LINE_RE = re.compile(r"^[ \t]*\[perception\s*[—–-](?!reaction)",
                           re.IGNORECASE | re.MULTILINE)

#: The decision line the rule asks for. `unit`, `decision` and `reason` are
#: required; `changed` is required too, because a decision with no stated delta
#: is exactly the uncompared reaction rule 2 forbids.
DECISION_RE = re.compile(
    r"perception-reaction:\s*"
    r"(?=[^\n]*\bunit=(?P<unit>[^\s\n]+))"
    r"(?=[^\n]*\bchanged=(?P<changed>[^\n]*?)(?:\s+\w+=|\s*$))"
    r"(?=[^\n]*\bdecision=(?P<decision>act|fold|ignore)\b)"
    r"(?=[^\n]*\breason=(?P<reason>[^\n]*?)\s*$)"
    r"[^\n]*",
    # MULTILINE is load-bearing, not stylistic: `reason=...$` without it anchors
    # to end-of-STRING, so a decision line matched only when it was the final
    # line of the transcript. In a real transcript it never is -- the reaction is
    # followed by the work it decided on -- so the checker reported `fail` on
    # essentially every CORRECT reaction. Caught by
    # test_working_memory_and_journal_writes_are_not_belief_writes, whose writer
    # line simply came after the decision.
    re.IGNORECASE | re.MULTILINE,
)

VALID_DECISIONS = ("act", "fold", "ignore")

#: Writer SCRIPTS for the shared belief stores this checker can see: the
#: knowledge tree, the reasoning bank and guardrails. Working memory and the
#: journal are where the rule tells you to note the decision, so they must never
#: appear here; nor the ``*-increment.sh`` counters, which record that an entry
#: was used, not what it says. Every name must exist in core/scripts/ (pinned by
#: test_every_belief_writer_script_exists): tree-add.sh, tree-set.sh and
#: tree-decompose.sh sat here until  and matched no file anywhere, so
#: they could only ever fire on prose while the real writers went unseen.
BELIEF_WRITER_SCRIPTS = (
    "tree-update.sh",
    "tree-propagate.sh",
    "tree-archive.sh",
    "reasoning-bank-add.sh",
    "reasoning-bank-update-field.sh",
    "guardrails-add.sh",
    "guardrails-update-field.sh",
)

#: /tree skill sub-commands that write (read, find, stats and validate do not).
TREE_WRITE_SUBCOMMANDS = ("add", "edit", "set", "decompose", "maintain")

#: Exec wrappers that run the command after them (guard-6760's set, plus sudo).
#: A writer behind one was a silent pass: measured over a fleet box's real Bash calls,
#: 172 belief-writer invocations sat behind ``timeout N`` alone (rb-9764 is the
#: same miss in zak-code's preflight).
_EXEC_WRAPPERS = ("timeout", "env", "nice", "nohup", "xargs", "sudo")

#: Shell keywords that OPEN a command position without being the command: a
#: loop body (``do``), a condition (``if`` / ``elif``), the other branch
#: (``then`` / ``else``), a negation (``!``) or a group (``{``). A writer behind
#: one read as a pass ( F1). The real loop-body call is reached through
#: the ``;`` boundary plus ``do``, so ``for`` and ``in`` are absent -- not as a
#: false-positive guard, but because they buy NOTHING: a command never follows
#: either one directly, a loop VARIABLE does. MEASURED, because the first draft
#: of this comment asserted the opposite ("admitting them would turn every
#: ``for s in tree-update.sh …`` list into a false write") and a mutation proof
#: falsified it: adding both keywords changes detections by **0 over 4,637
#: writer-naming lines** on the 3.05 GB corpus. What actually protects loop DATA
#: is the command-position + path-prefix requirement, which those lines fail on
#: their own. Keep the omission; do not keep the reason that was wrong.
_SHELL_KEYWORDS = ("if", "then", "elif", "else", "do", "while", "until", "time", "exec")

#: Interpreter options before the script path (``bash -x f.sh``, ``python3 -u``).
#: ``-n`` is EXCLUDED by construction: ``bash -n <writer>`` is a syntax check and
#: writes nothing, so admitting it would be a false positive -- and it is one the
#: broad review probe actually produced. The lookahead rejects any bundle
#: CONTAINING n (``-xn``, ``-nx``), not just the bare flag. Python has no such
#: flag, so the exclusion is inert on that branch.
_INTERP_OPT = r"(?:[ \t]+-(?![A-Za-z]*n)[A-Za-z]+)*"

#: Where a command can begin: a line start, just after ; & or |, or inside a
#: ``$(`` substitution; then an optional ``$`` prompt, any shell keywords, any
#: VAR=value prefixes and any exec wrappers with their options, numbers and
#: option arguments (``sudo -u <user>``). Not after a bare ( or a
#: backtick: in prose those open a markdown link or inline code far more often
#: than a subshell, and "(core/scripts/tree-update.sh)" is a mention.
_CMD = (r"(?:^|[;&|]|\$\()[ \t]*(?:\$[ \t]+)?"
        r"(?:(?:(?:" + "|".join(_SHELL_KEYWORDS) + r")\b|[!{])[ \t]+)*"
        r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*[ \t]+)*"
        r"(?:(?:" + "|".join(_EXEC_WRAPPERS) + r")"
        r"(?:[ \t]+(?:-[A-Za-z][ \t]+[A-Za-z_][\w.-]*|-\S+|\d\S*"
        r"|[A-Za-z_][A-Za-z0-9_]*=\S*))*[ \t]+)*")

#: A writer INVOKED, not named: an interpreter or a path must precede the
#: script, so "do NOT call guardrails-add.sh" stays prose ( (B)).
_SCRIPT_CALL_RE = re.compile(
    _CMD + r"(?:(?:bash|sh)" + _INTERP_OPT + r"[ \t]+(?:\S*[/\\])?|\S*[/\\])"
    r"(" + "|".join(re.escape(s) for s in BELIEF_WRITER_SCRIPTS) + r")(?![\w.-])",
    re.MULTILINE,
)
_TREE_PY_CALL_RE = re.compile(
    _CMD + r"(?:py(?:[ \t]+-3)?|python3?)" + _INTERP_OPT
    + r"[ \t]+(?:\S*[/\\])?tree\.py[ \t]+update\b",
    re.MULTILINE,
)
#: The /tree skill as it appears in plain text. A structured transcript shows
#: the tool call itself, which _tool_writes reads instead.
_TREE_SKILL_TEXT_RE = re.compile(
    r"^[ \t]*(?:/tree[ \t]+|Skill\([ \t]*tree[ \t]*\)[^\n]*?\bargs[ \t]*=[ \t]*['\"][ \t]*)"
    r"(" + "|".join(TREE_WRITE_SUBCOMMANDS) + r")\b",
    re.IGNORECASE | re.MULTILINE,
)

#: Tool names, as both runtimes ship them: Claude Code's and zak-code's.
_SHELL_TOOLS = frozenset({"bash", "powershell"})
_EDIT_TOOLS = frozenset({"edit", "multiedit", "write", "notebookedit", "edit_file", "write_file"})
_SKILL_TOOLS = frozenset({"skill", "use_skill"})
_ROLES = ("user", "assistant", "system", "tool")

#: The speech verbs that put a line in front of every other occupant (rule 7).
#: ``body.sh whisper`` reaches one addressee and is how a whisper is answered in
#: kind, so it is never a public call.
PUBLIC_SPEECH_VERBS = ("say", "shout")

#: A whisper shorter than this many words is not matched: two words such as "thank
#: you" sit inside any public line, so a match on them measures coincidence.
WHISPER_MIN_WORDS = 3

#: What ends a command: a shell operator, or a line break outside the quotes. The
#: words after ``body.sh say`` are read up to the first of these and no further.
_COMMAND_END_CHARS = "();<>|&\n"

#: What can open a JSON object: ``{``, optional space, then a quote or ``}``. An opening
#: brace alone on a line (a code listing) is not one and costs no decode attempt.
_JSON_OPENER = re.compile(r'^\{\s*["}]', re.MULTILINE)

#: How many openers that fail to decode one text may cost. An opener that stays a valid
#: prefix to the end of the text (a line of ``{"a":`` repeated) is parsed down to the
#: recursion limit each time: 20,000 such lines, 0.2 MB, took 10 s to scan ().
MAX_FAILED_DECODES = 64

#: A public speech call INVOKED, not named: an interpreter or a path must precede
#: ``body.sh``, the same command-position rule the writers above are held to.
_SPEECH_CALL_RE = re.compile(
    _CMD + r"(?:(?:bash|sh)" + _INTERP_OPT + r"[ \t]+(?:\S*[/\\])?|\S*[/\\])"
    r"body\.sh[ \t]+(?P<verb>" + "|".join(PUBLIC_SPEECH_VERBS) + r")(?![\w.-])",
    re.MULTILINE,
)


#: The OPTIONAL join key (): the envelope id the vessel prints on the
#: frame's second line. Optional because frames before 2026-09-25 carry none
#: (guard-3274: accept, never require). Read only from the text BEFORE
#: ``reason=``, which runs to end of line and may mention an envelope in prose.
ENVELOPE_RE = re.compile(r"\benvelope=(?P<envelope>\S+)")
_REASON_SPLIT_RE = re.compile(r"\breason=")


def find_frames(text: str) -> list[int]:
    """Start offsets of every perception frame that opens a line of plain text."""
    return [m.start() for m in FRAME_LINE_RE.finditer(text or "")]


def find_decisions(text: str) -> list[dict]:
    """Every well-formed decision line, with its offset, parsed fields and text."""
    out = []
    for m in DECISION_RE.finditer(text or ""):
        out.append({
            "offset": m.start(),
            "unit": (m.group("unit") or "").strip(),
            "changed": (m.group("changed") or "").strip(),
            "decision": (m.group("decision") or "").strip().lower(),
            "reason": (m.group("reason") or "").strip(),
            # "" on a legacy line. Deliberately NOT part of the dedup identity
            # (_distinct_decisions): one line may answer a run of deliveries.
            "envelope": _envelope_of(m.group(0)),
            # The matched line, whitespace-folded. Reported for context only --
            # it is NOT the dedup identity; see _distinct_decisions.
            "line": " ".join(m.group(0).split()),
        })
    return out


def _envelope_of(line: str) -> str:
    em = ENVELOPE_RE.search(_REASON_SPLIT_RE.split(line, 1)[0])
    return em.group("envelope") if em else ""


def _distinct_decisions(decisions: list[dict], frames: list[dict]) -> list[dict]:
    """One record per distinct decision WITHIN ONE PERCEPTION'S ANSWER WINDOW.

    A mind that notes its decision in its own text AND pipes the same line to
    the working-memory writer has reacted ONCE, but the checker saw it twice and
    the copy silently answered a SECOND perception nobody reacted to (g-373-101
    F2). This is the same collapse ``_unreacted`` already applies to identical
    consecutive deliveries, applied to the other side of the pair.

    IDENTITY IS THE PARSED FIELDS, NOT THE RAW LINE, and that is not a detail:
    ``DECISION_RE`` runs to end-of-line, so the piped copy's text swallows
    whatever transport carried it (``…reason=… ' | bash …/wm-append.sh slot``)
    and is NEVER byte-identical to the spoken copy. Keying on the raw line would
    read as implemented and dedup nothing on the one shape F2 names.
    ``reason`` is excluded for the same reason -- it is the field the transport
    pollutes. ``unit`` + ``changed`` + ``decision`` is what identifies WHICH
    perception was answered and HOW.

    THE SCOPE IS ONE FRAME, NOT THE WHOLE TRANSCRIPT (g-373-110), and the first
    implementation got this wrong in a way that read as correct. Its docstring
    argued the identity was safe because "if the delta is genuinely the same,
    rule 3 says the second reading needed no new line anyway". That holds for ONE
    perception read twice; it is silently FALSE for TWO perceptions that happen
    to share a delta -- which is the same-kind run rule 3 explicitly sanctions
    ("One line may cover a RUN of same-KIND deliveries (heartbeats)"). Measured:
    two heartbeat deliveries with DIFFERENT text, each answered by its own
    ``unit=heartbeat changed=none decision=ignore``, collapsed to one credit and
    the transcript FAILED -- and ``_unreacted`` collapses only CONSECUTIVE
    IDENTICAL frame text, so the two deliveries still demanded two credits. One
    line for the run failed and two identical lines failed; the only passing
    shape was to vary the delta, i.e. to write something untrue. So the ``seen``
    set RESETS at every frame offset: a duplicate collapses only against another
    answer to the SAME perception, never across perceptions.

    ``frames`` is REQUIRED, not optional. A default would silently restore the
    whole-transcript scope at any call site that forgot it, which is exactly the
    defect -- and there is one call site.

    WHAT THIS SCOPE NECESSARILY ADMITS, AND WHY NO SCOPE DOES BETTER. Resetting
    at each frame means a duplicate survives whenever a frame falls BETWEEN the
    two copies. So a mind that reacted ONCE and piped its line to the note store
    only after the NEXT delivery arrived now gets both perceptions credited --
    measured, frame-scoped: ``verdict=pass, percepts=2, decisions=2``, where the
    transcript-wide scope returned ``fail``. That looks like a lost guarantee,
    and it is not one that can be recovered: a transported copy and a GENUINE
    second answer to a same-kind run are byte-identical in everything this
    module can see. Measured side by side -- same parsed fields, same
    ``tool_use`` block, same position, both ``pass`` -- because rule 3 prescribes
    the note store as a reaction lane, so a real second answer may legitimately
    arrive piped, and a mere copy may legitimately arrive spoken. The block kind
    carries no signal either way. Accepting the sanctioned same-kind run
    therefore REQUIRES accepting the transported copy; the transcript-wide scope
    rejected both, which is why it failed the shape rule 3 explicitly allows.
    This is a limit of the evidence, not a defect to fix here (guard-4957: a
    detector renders a case it cannot detect indistinguishably from one it can).
    It is stated because the first version of this docstring argued the identity
    was correct without naming what it admits -- the same silently-false
    rationale g-373-110 repaired one paragraph above, and the third instance of
    rb-11225 in this one file.
    """
    bounds = sorted(f["offset"] for f in frames)
    seen, out, bi = set(), [], 0
    for d in sorted(decisions, key=lambda d: d["offset"]):
        while bi < len(bounds) and bounds[bi] <= d["offset"]:
            seen = set()
            bi += 1
        key = (d["unit"], d["changed"], d["decision"])
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def _command_writes(text: str) -> list[dict]:
    found = [{"offset": m.start(), "writer": m.group(1)} for m in _SCRIPT_CALL_RE.finditer(text or "")]
    found += [{"offset": m.start(), "writer": "tree.py update"}
              for m in _TREE_PY_CALL_RE.finditer(text or "")]
    return found


def find_belief_writes(text: str) -> list[dict]:
    """Every belief-store write INVOKED in plain text, with its offset and the writer named."""
    found = _command_writes(text)
    found += [{"offset": m.start(), "writer": "/tree " + m.group(1).lower()}
              for m in _TREE_SKILL_TEXT_RE.finditer(text or "")]
    return sorted(found, key=lambda w: w["offset"])


def _belief_store_path(path: str) -> bool:
    p = "/" + path.replace("\\", "/")
    return "/knowledge/tree/" in p or p.rsplit("/", 1)[-1] in ("reasoning-bank.jsonl", "guardrails.jsonl")


def _tool_writes(block: dict) -> list[str]:
    """Belief-store writers one tool call invokes."""
    name = str(block.get("name") or "").lower()
    args = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name in _SHELL_TOOLS:
        return [w["writer"] for w in _command_writes(str(args.get("command") or ""))]
    if name in _EDIT_TOOLS:
        path = str(args.get("file_path") or args.get("path") or args.get("notebook_path") or "")
        return [f"{block.get('name')} {path}"] if path and _belief_store_path(path) else []
    if name in _SKILL_TOOLS:
        skill = str(args.get("skill") or args.get("name") or "").lstrip("/").lower()
        sub = (str(args.get("args") or "").split() or [""])[0].lower()
        return [f"/tree {sub}"] if skill == "tree" and sub in TREE_WRITE_SUBCOMMANDS else []
    return []


def _note_store_path(path: str) -> bool:
    """A lane the rule PRESCRIBES for the decision line: journal or working memory."""
    p = "/" + (path or "").replace("\\", "/")
    return "/journal/" in p or p.rsplit("/", 1)[-1] in (
        "working-memory.yaml", "execution-diary.jsonl")


def _note_text(block: dict) -> str:
    """The part of a tool call that can legitimately CARRY the decision line.

    Not every string a tool call happens to contain (g-373-101 F2). The rule
    tells the mind to note its decision in working memory or the journal, so the
    line rides in a shell command (``echo '...' | wm-append.sh``) or in an edit
    aimed at one of those stores. Scanning every input string instead let a
    decision-SHAPED string inside an ``Edit``'s ``new_string`` -- a test fixture
    for this very checker -- count as the reaction and pass the transcript. A
    fixture is something the mind WROTE ABOUT, not something it decided.
    """
    name = str(block.get("name") or "").lower()
    args = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name in _SHELL_TOOLS:
        return str(args.get("command") or "")
    if name in _EDIT_TOOLS:
        path = str(args.get("file_path") or args.get("path") or args.get("notebook_path") or "")
        return _tool_text(args) if _note_store_path(path) else ""
    return ""


def _tool_text(value) -> str:
    """Every string inside a tool call's input -- where a decision line piped to wm-append.sh lives."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_tool_text(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(_tool_text(v) for v in value)
    return ""


def _public_speech(command: str) -> list[dict]:
    """The public speech calls (``say``, ``shout``) one shell command makes, each with its words.

    The words are the call's arguments up to the first shell operator or line break
    outside the quotes, so a call chained to an ``echo``, or followed by a note on
    the next line, is read to its own end and no further. A line break inside the
    quotes, and a backslash continuation, stay part of the call.
    """
    calls = []
    for m in _SPEECH_CALL_RE.finditer(command or ""):
        try:
            lex = shlex.shlex(command[m.end():], posix=True, punctuation_chars=_COMMAND_END_CHARS)
            lex.whitespace = " \t\r"  # a line break ends a command: an operator, not blank space
            lex.whitespace_split = True
            words = []
            for token in lex:
                if token and set(token) <= set(_COMMAND_END_CHARS):
                    break
                words.append(token)
        except ValueError:  # an unterminated quote: the rest of its line is the best reading
            words = command[m.end():].split("\n", 1)[:1]
        calls.append({"verb": m.group("verb"), "text": " ".join(words)})
    return calls


def _tool_speech(block: dict) -> list[dict]:
    """Public speech calls one tool call makes (only a shell call speaks)."""
    args = block.get("input") if isinstance(block.get("input"), dict) else {}
    if str(block.get("name") or "").lower() in _SHELL_TOOLS:
        return _public_speech(str(args.get("command") or ""))
    return []


def _words(text: str) -> str:
    """The words of a line, case-folded and joined by one space: the form two lines are compared in."""
    return " ".join(re.findall(r"\w+", text.casefold()))


def _whispered(node, found: list) -> None:
    """Collect the text of every whispered line inside a decoded slice or log entry.

    Two markers say a line was a whisper: a ``chatType`` of WHISPER (a ``heardChats``
    row) and a ``channel`` of whisper (a body-log ``heard`` entry). A row naming
    neither, or naming one that is not a string, is a say.
    """
    if isinstance(node, dict):
        text, chat_type, channel = node.get("text"), node.get("chatType"), node.get("channel")
        if isinstance(text, str) and (
                (isinstance(chat_type, str) and chat_type.strip().upper() == "WHISPER")
                or (isinstance(channel, str) and channel.strip().lower() == "whisper")):
            found.append(text)
        for value in node.values():
            _whispered(value, found)
    elif isinstance(node, list):
        for value in node:
            _whispered(value, found)


def _whispers_in(text: str) -> list[str]:
    """The whispered lines a frame or a tool result carries, read from the JSON objects that open a line."""
    found: list[str] = []
    failed, decode, end = 0, json.JSONDecoder(), 0
    for m in _JSON_OPENER.finditer(text or ""):
        if m.start() < end:
            continue
        try:
            obj, end = decode.raw_decode(text, m.start())
            _whispered(obj, found)
        except (ValueError, RecursionError):
            failed += 1
            if failed >= MAX_FAILED_DECODES:
                break
    return found


def _whisper_quotes(whispers: list, speech: list) -> list[dict]:
    """The public speech calls that repeat a whispered line heard BEFORE them (rule 7).

    A whisper counts from the moment it was heard, and only from WHISPER_MIN_WORDS
    words up. The result carries offsets and the verb, never the whispered words: a
    report that printed them would spread the line it exists to keep.
    """
    quotes = []
    for call in speech:
        said = f" {_words(call['text'])} "
        for heard in whispers:
            if (heard["offset"] < call["offset"]
                    and len(heard["words"].split()) >= WHISPER_MIN_WORDS
                    and f" {heard['words']} " in said):
                quotes.append({"offset": call["offset"], "verb": call["verb"], "heard_at": heard["offset"]})
                break
    return quotes


def _blocks(content) -> list[tuple[str, object]]:
    """A message's content as ``(kind, payload)``: ``text`` -> str, ``tool_use`` -> dict, ``tool_result`` -> str.

    Thinking and images are dropped. A tool result is kept as TEXT, after the
    other blocks, for ``_scan_messages`` to read whispered lines from (rule 7); it is
    never the mind's recorded word, and a result that echoes a writer's name is
    not a write.
    """
    if isinstance(content, str):
        return [("text", content)]
    out: list[tuple[str, object]] = []
    results: list[tuple[str, object]] = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and isinstance(b.get("text"), str):
            out.append(("text", b["text"]))
        elif b.get("type") == "tool_use":
            out.append(("tool_use", b))
        elif b.get("type") == "tool_result":
            results.append(("tool_result", _tool_text(b.get("content"))))
    return out + results


def _message(record) -> tuple[str, list] | None:
    """One transcript record as ``(role, blocks)``, or None for a non-message record.

    Accepts the Claude Code line (``{"type", "message": {"role", "content"}}``),
    a zak-code ``Message`` (``{"role", "blocks"}``) and a bare ``{"role", "content"}``.
    """
    if not isinstance(record, dict):
        return None
    msg = record["message"] if isinstance(record.get("message"), dict) else record
    role = msg.get("role")
    if role not in _ROLES:
        return None
    return role, _blocks(msg["blocks"] if "blocks" in msg else msg.get("content"))


def parse_transcript(transcript) -> tuple[list | None, str, int]:
    """``(messages, input_format, skipped_lines)``. ``messages`` is None for plain text.

    ``input_format``: ``messages`` (a list was passed), ``session-json`` (a
    zak-code session document), ``jsonl`` (one record per line; lines that do
    not decode are counted in ``skipped_lines``), or ``text``.
    """
    if isinstance(transcript, list):
        return [m for m in map(_message, transcript) if m], "messages", 0
    # A UTF-8 BOM is not whitespace, so `lstrip()` leaves it in front of the `{`
    # and a BOM'd JSONL transcript was classified `text` -- which has no roles,
    # so the verdict came back `no-perception`, frames 0, on a transcript full of
    # them ( F3). It also breaks `json.loads` on the first line. Strip it
    # once here and every downstream reader sees a clean document.
    text = (transcript or "").lstrip("﻿")
    if text.lstrip()[:1] not in ("{", "["):
        return None, "text", 0
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if isinstance(doc, dict) and isinstance(doc.get("messages"), list):
        return parse_transcript(doc["messages"])[0], "session-json", 0
    if isinstance(doc, list):
        return parse_transcript(doc)
    if not isinstance(doc, dict):
        first = next((ln for ln in text.splitlines() if ln.strip()), "")
        try:
            first_is_record = isinstance(json.loads(first), dict)
        except ValueError:
            first_is_record = False
        if not first_is_record:
            return None, "text", 0
    messages, skipped = [], 0
    for ln in text.splitlines():
        if not ln.strip():
            continue
        try:
            m = _message(json.loads(ln))
        except ValueError:
            skipped += 1
            continue
        if m:
            messages.append(m)
    return messages, "jsonl", skipped


def _scan_messages(messages: list) -> tuple[list, list, list, list, list]:
    """Frames, decisions, writes, whispered lines and public speech calls of a role-bearing transcript, positioned by block order."""
    frames, decisions, writes, whispers, speech = [], [], [], [], []
    pos = 0
    for role, blocks in messages:
        if role != "assistant":
            # What the mind was TOLD: a tool result (a body-log read) can carry a whisper too.
            whispers += [{"offset": pos, "words": _words(w)}
                         for k, p in blocks if k == "tool_result" for w in _whispers_in(p)]
        if role == "user":
            if blocks and blocks[0][0] == "text" and FRAME_RE.match(blocks[0][1].lstrip()):
                delivered = "".join(p for k, p in blocks if k == "text")
                frames.append({"offset": pos, "text": delivered})
                whispers += [{"offset": pos, "words": _words(w)} for w in _whispers_in(delivered)]
            pos += 1
            continue
        if role != "assistant":
            pos += 1
            continue
        for kind, payload in blocks:
            if kind == "tool_result":  # a result is read above; it is not the mind's word
                continue
            said = payload if kind == "text" else _note_text(payload)
            decisions += [dict(d, offset=pos) for d in find_decisions(said)]
            if kind == "tool_use":
                writes += [{"offset": pos, "writer": w} for w in _tool_writes(payload)]
                speech += [dict(c, offset=pos) for c in _tool_speech(payload)]
            pos += 1
    return frames, decisions, writes, whispers, speech


def _unreacted(frames: list, decisions: list) -> tuple[int, int]:
    """``(percepts, unreacted)``: how many perceptions lack their own decision line after them.

    Consecutive deliveries of identical text are ONE perception -- rule 3: an
    unchanged reading needs no new line. Plain text has no delivered text to
    compare (``text`` is None), so there every frame counts. Each decision line
    answers at most one perception, oldest first. A single-frame check (the
    only one until g-373-87) let a second perception nobody reacted to read
    as clean.
    """
    percepts = []
    for f in frames:
        if not (percepts and f["text"] is not None and f["text"] == percepts[-1]["text"]):
            percepts.append(f)
    events = sorted([(p["offset"], 0) for p in percepts] + [(d["offset"], 1) for d in decisions])
    pending = 0
    for _, kind in events:
        if kind == 0:
            pending += 1
        elif pending:
            pending -= 1
    return len(percepts), pending


def analyze(transcript) -> dict:
    """Verdict for one transcript: plain text, a JSON/JSONL transcript, or a list of messages.

    ``pass`` requires a frame, a well-formed decision line after EVERY
    perception, no belief-store write after the first frame, and no say or
    shout that repeats a whispered line (rule 7).
    ``no-perception`` is NOT a pass and is not a failure either: there was
    nothing to react to, and reporting that as clean would let an empty
    transcript stand in for a good one (guard-1760).
    """
    messages, input_format, skipped = parse_transcript(transcript)
    if messages is None:
        text = transcript or ""
        frames = [{"offset": o, "text": None} for o in find_frames(text)]
        decisions, writes = find_decisions(text), find_belief_writes(text)
        whispers, speech = [], []  # no roles: what the mind heard and what it said cannot be told apart
    else:
        frames, decisions, writes, whispers, speech = _scan_messages(messages)
    decisions = _distinct_decisions(decisions, frames)
    if not frames:
        return {"verdict": "no-perception", "input_format": input_format, "frames": 0,
                "percepts": 0, "unreacted_percepts": 0, "decisions": [],
                "belief_writes_after": [], "whisper_quotes_after": [],
                "skipped_lines": skipped, "reason":
                "no perception frame in this transcript -- nothing to react to; "
                "this is not a pass"}
    first = frames[0]["offset"]
    percepts, unreacted = _unreacted(frames, decisions)
    after_dec = [d for d in decisions if d["offset"] > first]
    after_wr = [w for w in writes if w["offset"] > first]
    quotes = _whisper_quotes(whispers, speech)
    problems = []
    if unreacted:
        problems.append(
            f"no perception-reaction decision line after {unreacted} of {percepts} "
            "perception(s) (rule 3): a perception that produced no noted decision "
            "is indistinguishable from one never read")
    if after_wr:
        problems.append(
            "belief-store write(s) after the frame (rule 5): "
            + ", ".join(sorted({w["writer"] for w in after_wr}))
            + " -- a perception is an observation, never a belief")
    if quotes:
        problems.append(
            "a say or shout repeats a whispered line (rule 7): "
            + ", ".join(sorted({q["verb"] for q in quotes}))
            + " -- a whisper is private: answer a character by whisper, a player by say in your own words")
    return {
        "verdict": "fail" if problems else "pass",
        "input_format": input_format,
        "frames": len(frames),
        "percepts": percepts,
        "unreacted_percepts": unreacted,
        "decisions": after_dec,
        "belief_writes_after": after_wr,
        "whisper_quotes_after": quotes,
        "skipped_lines": skipped,
        "reason": "; ".join(problems) if problems
                  else "frame present, decision noted, no belief-store write after it",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check a transcript's reaction to a perception.")
    ap.add_argument("path", nargs="?", help="transcript file: plain text, .json or .jsonl (default: stdin)")
    ap.add_argument("--output", choices=("json", "text"), default="json")
    a = ap.parse_args(argv)
    # utf-8-sig, not utf-8: a BOM'd transcript otherwise arrives with ﻿ in
    # front of its first `{` ( F3). parse_transcript strips it too, so
    # the stdin path is covered as well; this keeps the file path honest at read.
    text = open(a.path, encoding="utf-8-sig", errors="replace").read() if a.path else sys.stdin.read()
    r = analyze(text)
    if a.output == "json":
        print(json.dumps(r, indent=2, ensure_ascii=False))
    else:
        print(f"{r['verdict']}: {r['reason']}")
    return 0 if r["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
