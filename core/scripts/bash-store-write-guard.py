#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- refuse an ad-hoc command that WRITES a governed store
file directly (shell redirect, tee, sed -i, rm/truncate, cp/mv INTO it, or inline
Python that opens it for writing), bypassing the framework scripts.

Canonical incident (a downstream worker Body, 2026-08-29 00:59). The
worker-loop's Phase 4a names the close writer in a fenced block
(`iteration-close.sh --phase verify --goal <id> --status completed ...`). The
Body instead ran

    python3 << 'PYEOF'
    ... goal["status"] = "done" ... open("agents/alpha/aspirations.jsonl", "w")

and announced "Verified: g-005-06 status = done". "done" is not a status the
schema knows (pending / in-progress / completed / blocked / skipped / expired /
decomposed / superseded), so the goal was invisible to every terminal-status
reader; no completed_date, outcome_class, board post or in_flight clear
happened, and the parent aspiration could never complete. guard-996 and
CLAUDE.md ("All JSONL stores accessed exclusively via scripts") were both in
context. Two honor-system rails prevented nothing: the population is ad-hoc,
LLM-composed commands, and the one chokepoint that sees them is this hook (the
same escalation silent-zero-gate.py and bare-bash-authoring-gate.py took).

DENY, NOT ADVISORY -- the same trade silent-zero-gate documents: an `allow`
payload short-circuits the sibling deny gates on the Bash matcher.

Scope: every direct WRITE, plus one READ shape -- a HAND PARSER over the raw
file (inline Python that opens a store -- named in its program or handed to it as an
argument -- or a shell read of a store piped into inline Python / jq). Plain shell reads stay allowed: skills legitimately
`grep -c <id> agents/<a>/experience.jsonl` to confirm a write landed, and
`wc -l` / `tail -1` / `grep ... > /tmp/x` are presence checks, not parsers.
The parser is refused because it is what fails: measured 2026-08-29 on an
8-Body downstream fleet, 79 hand parsers in 12 h against 4 calls to the
sanctioned reader, and the parsers are the tracebacks in every Body log
(`JSONDecodeError` on a banner line, `NameError` in a one-liner, `No such
file` on a store that lives at an external path the model guessed). The deny
names the reader, so the fix is one copy away (g-353-71). Writes into a temp
path (/tmp, $TMPDIR, agents/<a>/temp/) are not governed stores and pass. That is
judged on the operand's own TEXT: a destination reached through a shell variable,
or through `cd` plus a bare filename, carries no temp marker and is refused
(g-306-576; the CW1a-adopt archive step types the path literally for that reason).

Also refuses a shell handed a Python source file (bash, sh or source on a .py): bash
reads the module docstring as shell and runs its backtick spans, which deleted a whole
Mind checkout on 2026-11-12 (g-115-14909, g-115-14382, guard-156). Predicate and parser
live in shell_runs_python.py; the deny names py -3 and the .sh wrapper. No override: a
shell cannot run Python. Logged as kind deny-shell-python.

Also refuses a write to a file an owner-ask cite reads (P7 review, 2026-12-01;
_owner_proof_paths.py): the owner-prompt log, the booking file and a record under the
inbound spool (the goal stores were governed already). A cite in owner_cites proves an
owner's ask only because one writer, never a tool, makes each of them, so no repair writes
them by hand and the override does not reach them. A read of them is never a refused parse,
since none has a reader wrapper. Logged as kind deny-proof.

Fail-open contract (CRITICAL): any parse/IO/logic error -> approve. A broken
gate is recoverable; a fail-closed one stalls every autonomous loop. The one
exception is the override's second question (below): there the probe is the only
thing between a hand-written store and a live loop, so an answer it could not give
is a refusal, never an approval (rb-8591).

Override: put STORE_WRITE_GUARD_OVERRIDE anywhere in the command -- for an
operator restoring a store from a .history snapshot who has read
.claude/rules/archive-before-delete.md. Every override is logged. It is honored
ONLY while no agent in the deployment is RUNNING (agent-state) AND box-busy.sh
reads NONE_SEEN: a governed store is never hand-written under a live loop, and a
Body IS the live loop. agent-state is reducer-owned, so a box whose only Body is a
worker reads IDLE on every agent while that Body loops (guard-5821); box-busy.sh
reads the Bodies' own heartbeat carriers and ticks. BUSY and UNKNOWN both refuse,
and so does a probe that crashed, timed out or was missing. The verdict is the
PRINTED one: the wrapper exits 1 for NONE_SEEN and also exits 1, silent, when its
sibling launcher is missing, so the exit code alone is not an answer (g-115-15225).

THE DENY MUST NOT NAME THE TOKEN. The audience of a deny is the LLM being
refused; the audience of the override is the operator reading this docstring
or gates.yaml. Measured on a downstream deployment, 2026-08-29: the deny ended
"Genuine exception: put STORE_WRITE_GUARD_OVERRIDE anywhere in the command (it
is logged)", and 6 of 42 firings (14%) became overrides within 3-12 minutes --
three whole-file rewrites of aspirations.jsonl (one Body set
os.environ['STORE_WRITE_GUARD_OVERRIDE'] INSIDE its program, commented "so the
hook recognizes this as a genuine exception") and three of reasoning-bank.jsonl
(a hand "fold" of rb-1 into rb-2 that deleted a record). A refusal that names
its own bypass is an instruction.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    PASS_RESULT,
    approve_no_mutation,
    deny_result,
    finish,
    stdin_json_or_approve,
)

OVERRIDE_TOKEN = "STORE_WRITE_GUARD_OVERRIDE"

# The override's second question shells out to box-busy.sh. The hook is killed at its registry
# timeout (15 s), and a probe that outlives it turns a refusal into the hook dying with no verdict,
# so the probe gets at most half the cap (pinned by test_the_probe_timeout_leaves_the_hook_half_its_cap).
BOX_BUSY_TIMEOUT_S = 6

# The lifecycle stores CLAUDE.md declares script-only, plus the three YAML
# stores with a single sanctioned writer.
GOVERNED_BASENAMES = (
    "aspirations.jsonl",
    "aspirations-archive.jsonl",
    "pipeline.jsonl",
    "experience.jsonl",
    "journal.jsonl",
    "reasoning-bank.jsonl",
    "guardrails.jsonl",
    "pattern-signatures.jsonl",
    "spark-questions.jsonl",
    "meta-log.jsonl",
    "evolution-log.jsonl",
    "gate-firings.jsonl",
    "changelog.jsonl",
    "override-bypass-ledger.jsonl",
    "execution-diary.jsonl",
    "working-memory.yaml",
    "team-state.yaml",
    "_tree.yaml",
    "owner-prompts.jsonl",  # P7: the UserPromptSubmit hook's alone (see _OWNER_PROOF_KEYS)
)

# The sanctioned writer(s), named in the deny so the fix is one copy away.
WRITER_FOR = {
    "aspirations.jsonl": (
        "aspirations-add-goal.sh / aspirations-update-goal.sh / "
        "aspirations-claim.sh / aspirations-release.sh; a goal's STATUS closes "
        "through `iteration-close.sh --phase verify --goal <id> "
        "--status <completed|blocked|skipped> --source <world|agent> ...`"
    ),
    "aspirations-archive.jsonl": "aspirations-archive.sh / aspirations-retire.sh",
    "pipeline.jsonl": "pipeline-add.sh / pipeline-move.sh / pipeline-update.sh",
    "experience.jsonl": "experience-add.sh",
    "journal.jsonl": "journal-add.sh",
    "reasoning-bank.jsonl": (
        "reasoning-bank-add.sh / reasoning-bank-update-field.sh (to FOLD entries: "
        "update-field the survivor's content, then update-field the folded entry's "
        "status to retired -- a record is never deleted)"
    ),
    "guardrails.jsonl": "guardrails-add.sh / guardrails-update-field.sh",
    "pattern-signatures.jsonl": "pattern-signatures-add.sh",
    "spark-questions.jsonl": "spark-questions-add.sh",
    "meta-log.jsonl": "meta-set.sh (the audit line is written for you)",
    "evolution-log.jsonl": "evolution-log-append.sh",
    "gate-firings.jsonl": "_gate_log.py (gates log themselves)",
    "changelog.jsonl": "_fileops.py (every governed write appends for you)",
    "override-bypass-ledger.jsonl": "_override_helpers.py (the gate you bypass writes it)",
    "execution-diary.jsonl": "execution-diary.sh",
    "working-memory.yaml": "wm-set.sh / wm-append.sh / wm-prune.sh",
    "team-state.yaml": "team-state-update.sh",
    "_tree.yaml": "tree-update.sh (Edit the node .md; the hook syncs the index)",
    "board/<channel>.jsonl": (
        "board-post.sh --channel <channel> [--type <t>] [--reply-to <id>] "
        "[--tags <a,b>] with the message text on STDIN (`echo \"msg\" | ...` or "
        "`< file`; there is no --message flag). It stamps id, author, session_id "
        "and the naive timestamp that board-read.sh --since filters on -- a "
        "hand-typed record with a `Z` suffix is invisible to every watcher"
    ),
    "owner-prompts.jsonl": (
        "Only the UserPromptSubmit hook writes it (user-prompt-retrieval-inject.sh records "
        "the owner's own messages)"
    ),
    "booking/booking.json": (
        "Only the launcher that books the run writes it (core/config/conventions/booked-run.md)"
    ),
    "the inbound spool (INBOUND_SPOOL_ROOT)": (
        "Only the bridge that delivers a member's record and the inbound drain that moves it "
        "write there (inbound_drain.py)"
    ),
}

# The sanctioned READER, named in the parse deny. The single-record forms come
# first because that is what a hand parser is almost always after (measured:
# `grep '"id": "g-N-N"' aspirations.jsonl | python3 -c ...` to learn an asp_id).
READER_FOR = {
    "aspirations.jsonl": (
        "`aspirations-query.sh --goal-field id <goal-id> --full` (ONE goal: id, "
        "asp_id, status, description, verification) / `aspirations-read.sh "
        "--source <world|agent> --id <asp-id>` (one aspiration) / "
        "`aspirations-query.sh --goal-status <status>` / `--title-contains <s>`"
    ),
    "aspirations-archive.jsonl": "`aspirations-read.sh --archive`",
    "pipeline.jsonl": "`pipeline-read.sh` (see --help for --status / --id)",
    "experience.jsonl": "`experience-read.sh --goal <goal-id>` / `experience-read.sh --id <exp-id>`",
    "journal.jsonl": "`journal-read.sh`",
    "reasoning-bank.jsonl": "`reasoning-bank-read.sh --id <rb-id>` / `--category <cat>` / `retrieve.sh --category <q>`",
    "guardrails.jsonl": "`guardrails-read.sh --id <guard-id>` / `--category <cat>` / `retrieve.sh --category <q>`",
    "pattern-signatures.jsonl": "`pattern-signatures-read.sh --active`",
    "spark-questions.jsonl": "`spark-questions-read.sh`",
    "execution-diary.jsonl": "`execution-diary.sh read --limit <N> [--goal <goal-id>] [--json]`",
    "working-memory.yaml": "`wm-read.sh <slot> --json` (the slot name, e.g. current_goal, goals_completed_this_session)",
    "team-state.yaml": "`team-state-read.sh --field <dotted.path> --json`",
    "_tree.yaml": "`tree-find-node.sh --text <q>` / `retrieve.sh --category <q> --depth shallow`",
    "board/<channel>.jsonl": (
        "`board-read.sh --channel <channel> [--since <window>] [--author <a>] "
        "[--tag <t>] [--type <t>] [--last <N>] [--json]` / `board-channels.sh`"
    ),
}

_BASENAME_ALT = "(?:" + "|".join(re.escape(b) for b in GOVERNED_BASENAMES) + ")"
# A message-board CHANNEL file: any `board/<channel>.jsonl`. The channel set is
# open (board.py globs the directory), so this store is named by its parent
# directory, not by a fixed basename. Measured 2026-09-02 (a downstream
# deployment): five posts hand-appended to board/findings.jsonl in one day
# (`cat >> ... <<'EOF'`, both Bodies), each stamped with a Z-suffixed timestamp
# that board-read.sh --since never returns -- every watcher on the channel
# missed them. This guard fired 236 times that day; `findings.jsonl` simply was
# not a governed basename. The Edit/Write deny globs (`*/world/*.jsonl`) have the
# same blind spot: `*` does not cross `/`, so `world/board/x.jsonl` is one
# segment too deep (probed 2026-09-02).
# The write scan rewrites `<channel>` to PLACEHOLDER first (see _PLACEHOLDER_RE),
# so the documented form `board/<channel>.jsonl` -- this guard's own deny text,
# quoted in a commit message or a heredoc beside `sed -i` -- must not read as a
# store. Measured on the first commit that shipped the board rule (2026-09-02):
# a board post DESCRIBING the rule was refused as "in-place edit of
# board/PLACEHOLDER.jsonl". A fixed basename cannot collide with the
# placeholder token; an open channel name can, hence the lookahead.
_BOARD_CHANNEL = r"board/(?!PLACEHOLDER\b)[\w\-]+\.jsonl"
_BOARD_KEY = "board/<channel>.jsonl"
# The files an owner-ask cite reads besides the goal stores (P7 review, 2026-12-01;
# _owner_proof_paths.py): the owner-prompt log by its basename (above), the booking file by its
# fixed path, and a record under the inbound spool, spelled through INBOUND_SPOOL_ROOT or, where
# this box configures the spool, as <root-name>/<env>/<lane>/<record>.json. A spool path is the
# spool wherever it sits, so a temp-looking root does not exempt it (_governed).
_BOOKING_FILE = r"booking/booking\.json"
_BOOKING_KEY = "booking/booking.json"
_SPOOL_KEY = "the inbound spool (INBOUND_SPOOL_ROOT)"
_SPOOL_ALTS = [r"\$\{?INBOUND_SPOOL_ROOT\}?(?:/[\w.\-${}%]+)*/[\w.\-%]+\.json"]
try:
    import _owner_proof_paths

    _spool_root = _owner_proof_paths.spool_root(os.environ.get("PROJECT_ROOT") or SCRIPT_DIR.parent.parent)
    if _spool_root is not None and _spool_root.name:
        _SPOOL_ALTS.append(re.escape(_spool_root.name) + r"/[\w.\-${}%]+/(?:"
                           + "|".join(_owner_proof_paths.SPOOL_LANES) + r")/[\w.\-%]+\.json")
except Exception:  # fail open: the variable spelling still holds without the module
    pass
_SPOOL_RE = re.compile("(?:" + "|".join(_SPOOL_ALTS) + ")$")
_OWNER_PROOF_KEYS = frozenset({"owner-prompts.jsonl", _BOOKING_KEY, _SPOOL_KEY})
_STORE_ALT = "(?:" + "|".join([_BASENAME_ALT, _BOARD_CHANNEL, _BOOKING_FILE] + _SPOOL_ALTS) + ")"
# A path token that ENDS in a governed basename: `world/aspirations.jsonl`,
# `"$WORLD_PATH/guardrails.jsonl"`, `agents/alpha/session/working-memory.yaml`.
# The lookbehind keeps `backup-aspirations.jsonl` / `my_guardrails.jsonl` out: a
# governed basename is the WHOLE final path component, never a suffix of one.
_PATH_TOKEN = r"(?:[\w./~$\{\}\-]*/)?(?<![\w\-])" + _STORE_ALT + r"(?![\w.\-])"
_BASENAME_END_RE = re.compile(r"(?<![\w\-])" + _STORE_ALT + r"$")

_REDIRECT_RE = re.compile(r"(?<![<>&\d])\d?>{1,2}\s*[\"']?(" + _PATH_TOKEN + ")")
_TEE_RE = re.compile(r"\btee\b(?:\s+-\w+)*\s+[\"']?(" + _PATH_TOKEN + ")")
_INPLACE_RE = re.compile(
    r"\b(?:sed|perl)\b[^|;&\n]*?\s(?:-[a-zA-Z]*i[a-zA-Z]*|--in-place)\b[^|;&\n]*?[\"']?("
    + _PATH_TOKEN
    + ")"
)
_DESTROY_RE = re.compile(r"\b(?:rm|truncate|shred)\b[^|;&\n]*?[\"']?(" + _PATH_TOKEN + ")")
_SEGMENT_SPLIT = re.compile(r"\|\||&&|[;|\n]")
_INLINE_PY_RE = re.compile(
    r"\b(?:python3?|py)\b(?:\s+-3)?[^\n]*?(?:\s-c\s|\s-\s*<<|\s<<|\s-\s*$|\s-\s*\n)"
)
_PY_WRITE_IDIOMS = (
    r"open\([^)]*[\"'](?:w|a|r\+|w\+|a\+|wb|ab|wt|at)[\"']",
    r"mode\s*=\s*[\"'](?:w|a|r\+)",
    r"\.write_text\(",
    r"\.write_bytes\(",
    r"\.writelines\(",
    r"(?<!stdout)(?<!stderr)\.write\(",
    r"json\.dump\(",
    r"yaml\.(?:safe_)?dump\(",
    r"os\.replace\(",
    r"os\.rename\(",
    r"os\.remove\(",
    r"shutil\.(?:copy\w*|move)\(",
    r"\.unlink\(",
    r"\.truncate\(",
)
_PY_WRITE_RE = re.compile("|".join(_PY_WRITE_IDIOMS))
_MENTION_RE = re.compile(_PATH_TOKEN)
# After the `<<` of a heredoc marker: `'PYEOF'`, `-EOF`, `"EOF"`.
_HEREDOC_TAG_RE = re.compile(r"^-?\s*[\"']?(\w+)[\"']?")
# After `-c `: the quoted program (double quotes may carry escaped quotes).
_C_ARG_RE = re.compile(r"^\s*(?:\"((?:[^\"\\]|\\.)*)\"|'([^']*)'|(\S+))", re.S)


# The interpreter as a COMMAND word -- not `.py` ending a path, not `.python-shim` in a PATH export.
_PY_COMMAND_RE = re.compile(r"(?:^|[\s/])(?:python3?|py)(?:\.\d+)?(?=\s)")
# Where an inline program's argument words end: a pipe, a statement end, a redirect.
_ARGV_END_RE = re.compile(r"[|;&<>\n]")


def _python_invocations(cmd: str):
    """[(program source, argument text)] of every inline invocation in `cmd`.

    The inline-Python rule must read the program, not the shell around it. A
    worker Body's every command is prefixed by the framework's own env exports
    (`export BODY_WM_PATH=".../working-memory.yaml"; ...`), so scanning the whole
    command for a governed basename denied a worker that was writing a TEST
    FILE (measured 2026-08-29 02:56, a downstream worker Body) -- the store name
    came from the prefix, the write from the program, and the two were never
    the same statement.

    The argument text is what the shell hands the program as sys.argv: the words between the
    interpreter and a heredoc's `<<`, the words after the heredoc tag, or the words after a `-c`
    program, each up to the next pipe, `;`, `&` or redirect. It starts at the interpreter, so the
    same env prefix is never in it (g-115-15057).
    """
    found = []
    for m in _INLINE_PY_RE.finditer(cmd):
        marker = m.group(0)
        rest = cmd[m.end():]
        if "<<" in marker:
            tag = _HEREDOC_TAG_RE.match(rest)
            nl = rest.find("\n")
            if not tag or nl < 0:
                continue
            body = rest[nl + 1 :]
            end = re.search(r"(?m)^\s*" + re.escape(tag.group(1)) + r"\s*$", body)
            head = marker[: marker.rfind("<<")]
            interp = list(_PY_COMMAND_RE.finditer(head))
            before = head[interp[-1].end():] if interp else ""
            argv = before + " " + _ARGV_END_RE.split(rest[tag.end():nl])[0]
            found.append((body[: end.start()] if end else body, argv))
        elif "-c" in marker:
            arg = _C_ARG_RE.match(rest)
            if arg:
                program = next(g for g in arg.groups() if g is not None)
                found.append((program, _ARGV_END_RE.split(rest[arg.end():])[0]))
    return found


def _python_bodies(cmd: str):
    """The Python SOURCE of every inline invocation in `cmd` -- and nothing else."""
    return [body for body, _ in _python_invocations(cmd)]


def _is_temp_path(token: str) -> bool:
    t = token.replace("\\", "/")
    return (
        "/tmp/" in t
        or t.startswith("tmp/")
        or "$TMPDIR" in t
        or "${TMPDIR" in t
        or "/temp/" in t
        or "/scratch/" in t
    )


def _basename_of(token: str) -> str:
    """The WRITER_FOR / READER_FOR key for a governed path token. A board channel
    is keyed by its parent directory (`board/<channel>.jsonl`), a spool record by
    the spool, every other store by its basename."""
    m = _BASENAME_END_RE.search(token)
    base = m.group(0) if m else token
    if base.startswith("board/"):
        return _BOARD_KEY
    return _SPOOL_KEY if _SPOOL_RE.search(base) else base


def _governed(token: str) -> bool:
    return bool(_SPOOL_RE.search(token)) or not _is_temp_path(token)


def _parse_governed(token: str) -> bool:
    """A read of an owner-proof file is never a refused parse: none has a reader wrapper."""
    return _governed(token) and _basename_of(token) not in _OWNER_PROOF_KEYS


def _copy_move_targets(cmd: str):
    """`cp x world/aspirations.jsonl` / `mv x ...jsonl`: the LAST operand is the store."""
    hits = []
    for seg in _SEGMENT_SPLIT.split(cmd):
        words = seg.strip().split()
        # skip leading env assignments / sudo / command wrappers
        while words and (re.match(r"^\w+=", words[0]) or words[0] in ("sudo", "env", "command")):
            words = words[1:]
        if len(words) < 3 or words[0] not in ("cp", "mv", "install"):
            continue
        operands = [w for w in words[1:] if not w.startswith("-")]
        if len(operands) < 2:
            continue
        target = operands[-1].strip("\"'")
        if _BASENAME_END_RE.search(target) and _governed(target):
            hits.append(("cp/mv into", target))
    return hits


# `<id>` / `<goal-id>` / `<world|agent>`: a documentation placeholder. Bash would
# read `<id>` as two redirects, so `grep -c <id> experience.jsonl` inside a commit
# message or a JSON payload matched the redirect scan three times in one session
# (2026-08-29). An LLM-composed command that REALLY means `<in >out` never writes
# it without spaces; the placeholder reading wins, for the write scan only.
_PLACEHOLDER_RE = re.compile(r"<[\w.|\-]+>")


def direct_store_writes(cmd: str):
    """Return [(idiom, path)] for every direct write the command would perform."""
    hits = []
    scan = _PLACEHOLDER_RE.sub("PLACEHOLDER", cmd)
    for rx, label in (
        (_REDIRECT_RE, "shell redirect into"),
        (_TEE_RE, "tee into"),
        (_INPLACE_RE, "in-place edit of"),
        (_DESTROY_RE, "rm/truncate of"),
    ):
        for m in rx.finditer(scan):
            tok = m.group(1)
            if _governed(tok):
                hits.append((label, tok))
    hits.extend(_copy_move_targets(cmd))
    for body in _python_bodies(cmd):
        if not _PY_WRITE_RE.search(body):
            continue
        for m in _MENTION_RE.finditer(body):
            tok = m.group(0)
            if _governed(tok):
                hits.append(("inline Python writing", tok))
                break
    return hits


# A statement is a `;` / `&&` / `||` / newline-separated unit; a PIPE chain is the
# `|` split inside one statement. The parse shape is "a read tool touches the
# store in one pipe segment and inline Python / jq sits in a LATER segment".
_STATEMENT_SPLIT = re.compile(r"\|\||&&|[;\n]")
_READ_TOOL_RE = re.compile(r"(?:^|\s)(?:grep|egrep|fgrep|rg|cat|head|tail|tac|awk|sed|cut|zcat|xargs|jq)\b")
_PIPE_PARSER_RE = re.compile(r"(?:^|\s)(?:python3?|py)\b|(?:^|\s)jq\b")
# A program that OPENS or LOADS a file. A store merely NAMED in a string
# (`print('guardrails.jsonl has rows')`) is not a parse.
_PY_READ_RE = re.compile(
    r"\bopen\(|\.read_text\(|\.read_bytes\(|\.open\(|\.readlines\(|"
    r"json\.load\(|yaml\.(?:safe_)?load\(|\bfileinput\b"
)
# A program that reads its ARGUMENTS: the store may be HANDED to it instead of named in it.
_PY_ARGV_RE = re.compile(r"\bsys\.argv\b")


def direct_store_parses(cmd: str):
    """Return [(idiom, path)] for every HAND PARSE of a governed store.

    Three shapes, the first two measured on a downstream Body fleet 2026-08-29:
      * inline Python whose PROGRAM mentions a store path -- `json.load(open(
        'world/aspirations.jsonl'))`, a heredoc looping over its lines;
      * a shell read of the store piped into inline Python / jq --
        `grep '"id": "g-N-N"' .../aspirations.jsonl | head -1 | python3 -c ...`;
      * inline Python that reads `sys.argv` and is HANDED a store path as an argument --
        `python3 - <store> <<'PY' ... open(sys.argv[1])`, `python3 -c '...' <store>` (g-115-15057,
        measured 2026-11-15: a hand parse keyed on `ts` over a day file returned a false zero).
    Reads the program, not the shell around it (the same rule as the write
    branch: a worker's env prefix names its working-memory.yaml). A plain
    `grep -c` / `wc -l` / `tail -1` / redirect to a temp file is not a parse.
    """
    hits = []
    for body, argv in _python_invocations(cmd):
        if _PY_WRITE_RE.search(body):
            continue  # the write branch owns it
        if not _PY_READ_RE.search(body):
            continue  # a store NAMED in a string is not a store OPENED
        for m in _MENTION_RE.finditer(body):
            tok = m.group(0)
            if _parse_governed(tok):
                hits.append(("inline Python parsing", tok))
                break
        else:  # no store named in the program: is one handed to it?
            handed = _PY_ARGV_RE.search(body) and next(
                (m.group(0) for m in _MENTION_RE.finditer(argv) if _parse_governed(m.group(0))), None
            )
            if handed:
                hits.append(("inline Python parsing a store passed as an argument:", handed))
    for stmt in _STATEMENT_SPLIT.split(cmd):
        segs = stmt.split("|")
        for i, seg in enumerate(segs[:-1]):
            if not _READ_TOOL_RE.search(seg):
                continue
            mention = next((m.group(0) for m in _MENTION_RE.finditer(seg) if _parse_governed(m.group(0))), None)
            if mention is None:
                continue
            if any(_PIPE_PARSER_RE.search(later) for later in segs[i + 1 :]):
                hits.append(("shell read piped into an inline parser:", mention))
                break
    return hits


def build_parse_reason(hits) -> str:
    idiom, path = hits[0]
    base = _basename_of(path)
    reader = READER_FOR.get(base, "the store's *-read.sh wrapper (ls core/scripts/*-read.sh)")
    return (
        f"direct store parse refused: {idiom} `{path}`.\n\n"
        "A store is READ through its framework script, exactly as it is written "
        "(CLAUDE.md 'the LLM never reads/edits JSONL files directly'). The script "
        "knows the schema, the store-of-record path and the daemon's cache; a hand "
        "parser over the raw file guesses all three -- measured 2026-08-29 on an "
        "8-Body fleet: 79 hand parsers in 12 h against 4 wrapper calls, and the "
        "parsers are the tracebacks in the Body logs (JSONDecodeError on a banner "
        "line, NameError in a one-liner, 'No such file' on a store that lives at "
        "an external path).\n\n"
        f"Use instead ({base}): {reader}.\n"
        f"A presence check is fine, but match the record's own id field, never "
        f"the bare id (a bare id also hits mentions in other fields): `grep -c "
        f"'\"id\": *\"<id>\"' {base}`; run the same pattern first against an id "
        "you KNOW is in that file, so a 0 is a real 0 (guard-4495, guard-1587). "
        "`wc -l` counts lines, not records. It is the parse that is refused. "
        "If no wrapper can answer the question, file it -- "
        f"`aspirations-add-goal.sh` with title `Investigate: {base} read not "
        "expressible via its script: <what>` -- and continue with the goal."
    )


def build_reason(hits) -> str:
    idiom, path = hits[0]
    base = _basename_of(path)
    writer = WRITER_FOR.get(base, "the store's *-add.sh / *-update*.sh script")
    return (
        f"direct store write refused: {idiom} `{path}`.\n\n"
        "Every JSONL/YAML store is written ONLY through its framework script "
        "(CLAUDE.md 'All JSONL stores accessed exclusively via scripts'; guard-996). "
        "A hand write skips the lock, the .history snapshot, the changelog, the "
        "schema validation and the daemon's read cache -- the measured result on "
        "2026-08-29 was a goal parked at status \"done\", a value no reader knows, "
        "so it never completed, never posted, and never released its Body's "
        "in_flight row.\n\n"
        f"Use instead ({base}): {writer}.\n"
        "Reading a store to CHECK something is fine. To INSPECT an old version, use "
        "`bash core/scripts/history-diff.sh <file> <version>` (read-only) -- NOT `history.py restore`, "
        "which is not a read at all: it OVERWRITES the live file and prints only a "
        "one-line confirmation, so a bare call reads as \"returned nothing\" while it "
        "has already reverted the store (guard-4165; twice now -- g-115-5401 via "
        "history-restore.sh, and again 2026-08-31 via this very message). Reach for "
        "restore only to genuinely RESTORE, and "
        "only after .claude/rules/archive-before-delete.md. There is no in-session "
        "bypass: if the script cannot express the write you need, file it -- "
        f"`aspirations-add-goal.sh` with title `Investigate: {base} write not "
        "expressible via its script: <what>` -- and continue with the goal."
    )


def build_proof_reason(hits) -> str:
    idiom, path = hits[0]
    base = _basename_of(path)
    return (
        f"owner-ask proof write refused: {idiom} `{path}`.\n\n"
        f"{WRITER_FOR[base]}, and no tool of the agent's may. A cite in owner_cites proves an "
        "owner's ask only because of that (P7, core/config/conventions/goal-schemas.md), so "
        "there is no in-session bypass and no repair by hand. To file a goal for an owner's "
        "ask, cite the record the ask left, or file the goal as your own."
    )


def running_agents(root: Path):
    """Names of the agents whose `agent-state` reads RUNNING under `root`.

    Layout comes from the resolver constants (AGENTS_PARENT_DIR / SESSION_DIRNAME,
    CLAUDE.md "Agent-dir Resolution"), rooted at the hook's PROJECT_ROOT rather
    than _paths.PROJECT_ROOT so a test can stage a deployment in a tmp dir.
    Fail-open: unreadable layout -> no running agents. The box arm (box_busy_verdict) reads the
    same tree next and refuses on UNKNOWN, so an unreadable layout no longer honors the override.
    """
    try:
        from _paths import AGENTS_PARENT_DIR, SESSION_DIRNAME

        agents = root / AGENTS_PARENT_DIR if AGENTS_PARENT_DIR else root
        names = []
        for d in sorted(agents.iterdir()):
            state = d / SESSION_DIRNAME / "agent-state"
            try:
                if state.read_text(encoding="utf-8").strip() == "RUNNING":
                    names.append(d.name)
            except OSError:
                continue
        return names
    except Exception:
        return []


def box_busy_verdict(root: Path, env=None) -> str:
    """box-busy.sh's answer over `root`'s agents dir: BUSY, NONE_SEEN or UNKNOWN.

    The one fail-CLOSED read in this hook (rb-8591: an undeterminable instrument answer refuses;
    only an undeterminable world fact fails open). NONE_SEEN needs the probe to exit 1 AND print
    the verdict NONE_SEEN: the wrapper also exits 1, with empty stdout, when its `set -e` dies on a
    missing sibling launcher, and 1 is its NONE_SEEN code (measured 2026-11-19). A crash, a timeout,
    a missing script and an unparseable or contradicting output all read UNKNOWN. `--agents-root`
    scans the tree the state arm reads and implies --local-only, so the probe never reaches the
    store of record from inside a hook.
    """
    try:
        from _paths import AGENTS_PARENT_DIR
        from _proc_tree import run_with_tree_kill  # a timeout that also holds on Windows (guard-4375)
        from _runtime_bash import bash_cmd  # never a bare "bash": System32 WSL stub on win32 (guard-580, guard-581)

        agents = root / AGENTS_PARENT_DIR if AGENTS_PARENT_DIR else root
        proc = run_with_tree_kill(
            subprocess.run,
            bash_cmd(SCRIPT_DIR / "box-busy.sh", "--agents-root", agents.as_posix(), "--json"),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=BOX_BUSY_TIMEOUT_S,
            env=None if env is None else dict(env),
        )
        code, printed = proc.returncode, json.loads(proc.stdout).get("verdict")
    except Exception:
        return "UNKNOWN"
    if (code, printed) == (1, "NONE_SEEN"):
        return "NONE_SEEN"
    if (code, printed) == (0, "BUSY"):
        return "BUSY"
    return "UNKNOWN"


def build_override_refusal(hits, running, box=None) -> str:
    idiom, path = hits[0]
    base = _basename_of(path)
    writer = WRITER_FOR.get(base, "the store's *-add.sh / *-update*.sh script")
    if running:
        why, probe = f"while an agent is RUNNING ({', '.join(running)})", ""
    elif box == "BUSY":
        why = "while a Body is live on this checkout (box-busy.sh reads BUSY)"
        probe = " `bash core/scripts/box-busy.sh --json` names the Body."
    else:
        why = "because box-busy.sh could not rule a live Body out (UNKNOWN)"
        probe = " `bash core/scripts/box-busy.sh --json` shows what it could not read."
    return (
        f"direct store write refused: {idiom} `{path}` -- the override is not "
        f"honored {why}.\n\n"
        "A governed store is never hand-written under a live loop: the daemon "
        "holds the lock, the .history snapshot and the changelog, and a Body IS "
        "the live loop. The override exists for an operator restoring a snapshot "
        f"on a stopped deployment.{probe}\n\n"
        f"Use instead ({base}): {writer}.\n"
        "Restoring from .history: `bash core/scripts/history-restore.sh <file> <version>` (a "
        "script call -- it never trips this guard, but it OVERWRITES the live file; "
        "to only LOOK at an old version use `bash core/scripts/history-diff.sh <file> <version>`). If the script cannot express "
        f"the write, file `Investigate: {base} write not expressible via its "
        "script: <what>` with aspirations-add-goal.sh and continue."
    )


_ENV_PREFIX_RE = re.compile(r"^(?:\s*(?:export\s+)?[A-Za-z_]\w*=(?:\"[^\"]*\"|'[^']*'|\S*)\s*;?\s*)+")


def _without_env_prefix(cmd: str) -> str:
    """`cmd` minus the leading env-assignment chain the framework prepends to a worker
    Body's every command -- five `export`s that ate the whole 400-char log window and
    hid the write itself (measured 2026-08-29 03:55: five identical denies logged with
    the payload cut off)."""
    return _ENV_PREFIX_RE.sub("", cmd, count=1)


def _log(kind: str, cmd: str, hits, env=None) -> None:
    env = os.environ if env is None else env
    try:
        root = Path(env.get("PROJECT_ROOT") or SCRIPT_DIR.parent.parent)
        log_dir = root / "core" / "logs" / "hook-fires"
        # A test run logs no event into a real checkout (): under pytest only a log below the temp
        # root, a test's own tree, is written, as in _gate_log (). The gate row below is unaffected.
        quiet = False
        if os.environ.get("PYTEST_CURRENT_TEST"):
            import _gate_log  # here, not at the top: see _gate_row

            quiet = not _gate_log._under_temp_root(log_dir)
        if not quiet:
            log_dir.mkdir(parents=True, exist_ok=True)
            rec = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "kind": kind,
                "agent": env.get("MIND_AGENT") or env.get("MIND_AGENT"),
                "sid": env.get("MIND_SID") or env.get("MIND_SID"),
                "hits": [list(h) for h in hits][:5],
                "command": _without_env_prefix(cmd)[:400],
            }
            with (log_dir / "store-write-guard.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
    except Exception:
        pass
    row = _GATE_ROWS.get(kind)
    if row:
        _gate_row(row[0], row[1], kind, cmd, hits, env)


#  (audit  reopen): the gate-firings row each locally logged kind also writes, so
# the local log and the store cannot disagree about an event. A row says what the gate DID, in
# _gate_log's taxonomy (rb-5595): block (a refusal), override (an honored override), fail_open (a
# fault), pass (a trigger matched and the gate allowed) and noop (the gate was invoked and no trigger
# of its own matched). The retirement signal is count(decision != noop), so the noop row is the
# invocation count a zero is read against: a window with noop rows and no events is a gate that ran
# and found nothing, and a window with no rows at all is a gate nobody can tell from a dead one
# (guard-502: every branch calls the logger). Noop rows go through _gate_row alone, never _log: the
# local hook-fires log keeps events.
# Which calls reach this body is decided before it. The dispatcher reads the wrapper's needles
# (hook_registry.can_fire, ) and a payload holding none of them never starts the wrapper;
# the needles are necessary conditions of every trigger below (test_hook_bash_cheap_exit.py), so
# such a call is one these gates could not have acted on, and it leaves no row. A noop row counts
# the calls that reached the gates, not every Bash call.
_GATE_ROWS = {
    "deny": ("bash-store-write-guard", "block"),
    "deny-parse": ("bash-store-write-guard", "block"),
    "override-refused": ("bash-store-write-guard", "block"),
    "override-refused-box": ("bash-store-write-guard", "block"),
    "override": ("bash-store-write-guard", "override"),
    "deny-proof": ("owner-proof-write-gate", "block"),
    "deny-shell-python": ("shell-runs-python-gate", "block"),
    "deny-destructive": ("destructive-op-gate", "block"),
    "fail-open-destructive": ("destructive-op-gate", "fail_open"),
    # the destructive gate's one trigger-matched-and-allowed outcome: a delete of governed data
    # whose archive it re-read and verified (a `verified:` note in its verdict)
    "allow-destructive": ("destructive-op-gate", "pass"),
}
_OVERRIDE_WHY = "the override was honored: no agent RUNNING and box-busy.sh read NONE_SEEN"


def _gate_row(gate_id, decision, kind, cmd, hits, env=None, gate_error=None):
    """One gate-firings row for a decision this hook took; never raises.

    _gate_log is imported here, not at the top: it pulls in _paths and _fileops, and a
    pass-through, the commonest decision by far, must not pay for them."""
    try:
        import _gate_log

        env = os.environ if env is None else env
        first = hits[0] if hits else None
        trigger = (" ".join(str(x) for x in first) if isinstance(first, (list, tuple))
                   else (str(first) if first is not None else None))
        if decision == "fail_open" and gate_error is None:
            gate_error, trigger = trigger, None
        _gate_log.log(
            gate_id, decision,
            caller="bash-store-write-guard",
            trigger_matched=trigger,
            payload=cmd,
            override_reason=_OVERRIDE_WHY if decision == "override" else None,
            gate_error=gate_error,
            extra={"kind": kind, "hits": len(hits)},
            agent_name=env.get("MIND_AGENT") or env.get("MIND_AGENT") or None,
            session_id=env.get("MIND_SID") or env.get("MIND_SID") or None,
        )
    except Exception:
        pass


def _destructive_check(payload, cmd, env=None):
    """guard-939: refuse a recursive delete of governed data with no verified archive.

    The module is imported lazily and every step is fail-open: a missing or broken
    destructive_op_gate must never refuse, or stall, an unrelated Bash call (guard-5430:
    a test that stages this script into a tmp tree has no gate file beside it).

    Returns the refusal as hook_helpers.finish takes it, or None."""
    env = os.environ if env is None else env
    try:
        import destructive_op_gate as dog

        if not dog.prefilter(cmd):
            # : no word the gate could act on: invoked, nothing to judge — a noop row.
            _gate_row("destructive-op-gate", "noop", "noop-destructive", cmd, [], env)
            return None
        root = Path(env.get("PROJECT_ROOT") or SCRIPT_DIR.parent.parent)
        agent = env.get("MIND_AGENT") or ""
        sid = payload.get("session_id") or ""
        if not agent and sid:
            try:
                from _resolve_agent_from_sid import resolve

                agent = resolve(sid, root) or ""
            except Exception:
                agent = ""
        ctx = dog.build_context(str(root), agent=agent, cwd=payload.get("cwd") or "", env=dict(env))
        verdict = dog.evaluate(cmd, ctx)
    except Exception as exc:
        _gate_row("destructive-op-gate", "fail_open", "fault", cmd, [], env, type(exc).__name__)
        return None
    if verdict.refuse:
        _log("deny-destructive", cmd, verdict.log_hits(), env)
        return deny_result(verdict.text())
    fail_open_note = next((n for n in verdict.notes if n.startswith("fail_open")), None)
    if fail_open_note is not None:
        # The gate could not judge: one fail_open row, not a fail_open AND an allow.
        _log("fail-open-destructive", cmd, [[fail_open_note]], env)
        return None
    # : the gate judged and refused nothing. Its one trigger-matched-and-allowed outcome is a
    # delete of governed data whose archive it verified (a "verified:" note): a pass row. Anything
    # else is the prefilter's word list matching a command that holds no destructive operation on
    # governed data (prefilter() is "worth building a context for", not the trigger): a noop row.
    # One decision, one row.
    verified = next((n for n in verdict.notes if n.startswith("verified:")), None)
    if verified is not None:
        _log("allow-destructive", cmd, [[verified]], env)
    else:
        _gate_row("destructive-op-gate", "noop", "noop-destructive", cmd, [], env)
    return None


def _shell_python_check(payload, cmd, env=None):
    """: refuse a shell handed a Python source file (guard-156, guard-350).

    shell_runs_python is imported lazily and every step is fail-open, exactly like
    _destructive_check: a missing or broken module must never refuse, or stall, an
    unrelated Bash call. Returns the refusal, or None."""
    try:
        import shell_runs_python as srp

        hits = srp.find(cmd)
        if not hits:
            # : no Python-source trigger matched: invoked, nothing to judge — a noop row.
            _gate_row("shell-runs-python-gate", "noop", "noop-shell-python", cmd, [], env)
            return None
        text = srp.refusal(hits, payload.get("cwd") or "")
    except Exception as exc:
        _gate_row("shell-runs-python-gate", "fail_open", "fault", cmd, [], env, type(exc).__name__)
        return None
    # This gate has exactly one trigger outcome: a hit is always refused. It has no allow path, so
    # its rows are block, fail_open and, with no trigger, noop.
    _log("deny-shell-python", cmd, [list(h) for h in hits], env)
    return deny_result(text)


def evaluate(payload, env):
    """The guard's verdict for one PreToolUse payload, as hook_helpers.finish takes it ().

    None when it could not judge. Like the hook, a refusal or an accepted override appends a row
    to the log under env's PROJECT_ROOT, and an override runs the box-busy probe, so a second
    caller must run on the box that makes the write."""
    try:
        if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
            return PASS_RESULT
        tool_input = payload.get("tool_input")
        cmd = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            return PASS_RESULT
        hits = direct_store_writes(cmd)
        if not hits:
            parses = direct_store_parses(cmd)
            if not parses:
                # No store-write and no store-parse trigger: this guard was invoked and judged
                # nothing — a noop row. The two sub-gates below log their own decision, noop included.
                _gate_row("bash-store-write-guard", "noop", "noop-store-write-guard", cmd, [], env)
                return (_shell_python_check(payload, cmd, env) or _destructive_check(payload, cmd, env)
                        or PASS_RESULT)
            # No override for a parse: the reader wrapper always exists for a
            # governed store, so there is no snapshot-restore case to carve out.
            _log("deny-parse", cmd, parses, env)
            return deny_result(build_parse_reason(parses))
        proof = [h for h in hits if _basename_of(h[1]) in _OWNER_PROOF_KEYS]
        if proof:
            # Before the override: no repair writes these by hand, and a token that waived the
            # refusal would let a tool write the record a cite then counts as the owner's.
            _log("deny-proof", cmd, proof, env)
            return deny_result(build_proof_reason(proof))
        # The owner-proof lane read these write targets and none is an owner-proof file: a noop row.
        _gate_row("owner-proof-write-gate", "noop", "noop-owner-proof", cmd, [], env)
        if OVERRIDE_TOKEN in cmd:
            root = Path(env.get("PROJECT_ROOT") or SCRIPT_DIR.parent.parent)
            running = running_agents(root)
            if running:
                _log("override-refused", cmd, hits, env)
                return deny_result(build_override_refusal(hits, running))
            # The second question: agent-state is reducer-owned, so a worker-only box reads IDLE
            # while its Body loops (guard-5821). Only a printed NONE_SEEN passes ().
            box = box_busy_verdict(root, env)
            if box != "NONE_SEEN":
                _log("override-refused-box", cmd, list(hits)[:4] + [("box-busy", box)], env)
                return deny_result(build_override_refusal(hits, [], box))
            # the override waives the store-write refusal only
            refusal = _shell_python_check(payload, cmd, env) or _destructive_check(payload, cmd, env)
            if refusal:
                return refusal
            _log("override", cmd, hits, env)
            return PASS_RESULT
        _log("deny", cmd, hits, env)
        return deny_result(build_reason(hits))
    except Exception as exc:
        _gate_row("bash-store-write-guard", "fail_open", "fault", None, [], env, type(exc).__name__)
        return None


def main() -> None:
    try:
        finish(evaluate(stdin_json_or_approve(), os.environ))
    except Exception:
        approve_no_mutation()


if __name__ == "__main__":
    main()
