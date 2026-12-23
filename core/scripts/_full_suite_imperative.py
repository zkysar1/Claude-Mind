#!/usr/bin/env python3
"""Predicate + imperative text for the full-suite JIT advisory ().

SINGLE SOURCE OF TRUTH, in an underscore-named module so it is importable --
`full-suite-imperative-gate.py` is hyphenated and cannot be imported, which is
the same reason `_gradle_tests_predicate.py` exists next door. The gate and its
tests both import from here; neither re-types the predicate (rb-8183: a copied
predicate agrees on the day it is written and stops agreeing the first time
either side is edited, with nothing going red to say so).
"""

import os
import re
import shlex
import subprocess
import time

OVERRIDE_TOKEN = "FULL_SUITE_IMPERATIVE_OVERRIDE"

# Trigger families, matched at COMMAND POSITION -- never as a bare mention.
#
# The naive form (`\bpytest\b` anywhere in the command) fires on `grep pytest
# notes.md`, on a heredoc documenting the runner, and on this module's own test
# file. The sibling gradle gate explicitly ACCEPTS that trade, and is right to:
# for a DENY, a false positive costs one refused token while a false negative
# costs a silent zero-test run. The trade INVERTS for an advisory -- nothing is
# refused, so a false positive is pure noise on a channel whose only job is to
# be read, and this gate fires on ordinary daily commands rather than on a
# mistake. Hence the statement-structure resolution below.

_SEPARATOR_RE = re.compile(r"(?:\|\||&&|[;|&\n])")
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# Wrappers that take the real command as their tail.
#
# `bash` and `sh` are in here because `bash core/scripts/run-full-suite.sh` is
# the form this repo actually uses -- every invocation in the rules, the skills
# and the runbooks is written that way. Leaving them out made the gate miss its
# single most common trigger while every hand-written probe (`pytest ...`,
# `./gradlew ...`) still passed, which is the shape of a predicate that tests
# green and is inert in production (guard-920).
#
# `bash -c "..."` is NOT unwrapped: stripping the wrapper leaves `-c` as the
# head, which matches nothing, so it silently does not fire. That is deliberate
# -- unwrapping a quoted payload correctly is more machinery than an advisory
# justifies, and fail-quiet is the safe direction when nothing is being refused.
_WRAPPERS = frozenset(
    {
        "sudo", "env", "time", "nohup", "command", "exec", "xargs", "nice",
        "stdbuf", "bash", "sh", "zsh",
    }
)

_FRAMEWORK_HEAD_RE = re.compile(
    r"^(?:[\w./\\-]*[/\\])?(?:run-full-suite(?:\.sh|\.py)?|pytest)$"
)

# The EXPENSIVE form specifically. _FRAMEWORK_HEAD_RE lumps a 3-second
# `pytest test_one.py` together with a 3-5 HOUR full-suite launch, and only
# the launch prints a VERDICT line or runs for hours. So the six-point
# imperative and the consult below go out on the runner alone, where the
# trigger fires rarely, and any other pytest gets TARGETED_NOTE. Until
# 2026-12-19 every pytest got the whole imperative (: three targeted
# runs in one session, the same 8.1K block three times), which is how a
# reader learns to skip the banner.
_FULL_SUITE_HEAD_RE = re.compile(
    r"^(?:[\w./\\-]*[/\\])?run-full-suite(?:\.sh|\.py)?$"
)
_PYTHON_HEAD_RE = re.compile(r"^(?:[\w./\\-]*[/\\])?(?:python3?(?:\.exe)?|py)$")
_GRADLE_HEAD_RE = re.compile(r"^(?:[\w./\\-]*[/\\])?gradlew(?:\.bat)?$")

FRAMEWORK_IMPERATIVE = """\
run-full-suite is about to run.

COST, BEFORE ANYTHING ELSE: the full suite is HOURS, not minutes, and it can
still end in VERDICT: INVALID. Measured 2026-09-22, 8-core Windows box, 1545
files in 4 SEQUENTIAL chunks: chunk 00 41 min, chunk 01 63 min -- the chunked
half alone projects ~3.5-4 h, before the invisible + shell + domain halves,
and you may not commit for that whole window (point 6). So, first:
  - Is a TARGETED run enough? Only a deep-code CLOSURE claim needs the full
    suite; anything else is served by the files and dirs you touched.
  - If a human is present, SAY you are starting it and roughly how long. They
    are the one waiting, and they cannot see this block.
  - `--parallel N` exists (pytest-xdist `--dist load`; default OFF; measured
    2.19x on one 501-test dir). Read its two caveats in run-full-suite.py --
    it weakens the contention verdict further -- before reaching for it.

Six things decide whether its output means anything
(.claude/rules/run-full-suite-after-deep-code.md):

1. READ THE `VERDICT:` LINE FIRST, before any number above it. A run reporting
   `TOTAL: N passed, 0 failed, 0 errors` with every per-chunk line reading
   `0 failed` can still be `VERDICT: INVALID (contended)`, which means the
   number means NOTHING. Confirmed on four boxes.
2. `VERDICT: GENUINE` CAN BE FALSE. Failures confined to one chunk with later
   chunks clean is contention, however large or small the count -- a SMALL
   count is more suspicious, not less, because 14 failures look individually
   plausible enough to triage one by one. Re-run the worst-hit chunk's files
   solo first; `run-full-suite.sh --triage` chains that and also reports
   OWNERSHIP, so you do not file a duplicate against a tracked red.
3. THE CHUNK LADDER IS A RETRY PROTOCOL, NOT A SETTING. 8 -> 12 -> 16 -> 20 ->
   24 -> 28 -> 32. A rung is never inheritable -- not from another box, and not
   from your own earlier run on this one. Escalate only when the VERDICT says
   to, and never read a contended run's totals as a regression.
4. NEVER PIPE THE RUNNER. A trailing `| tail` replaces its exit code with the
   pipe's, destroying the exit-2 INVALID signal, and a bounded window discards
   the VERDICT line itself. Redirect to a file OUTSIDE any synced tree, then
   Read it.
5. `VERDICT: CLEAN` SCOPES TO THE CHUNKED PYTEST HALF ONLY. Also grep `^FAIL`
   for the invisible (main()-style + shell) suites and the domain half --
   each half reports separately and none may ride under the chunked verdict.
   (mind_api/tests folded into the chunked pool 2026-08-20, g-115-6942.)
6. ON A BUSY BOX, PIN THE TREE BEFORE YOU LAUNCH. `VERDICT: INVALID
   (tree-moved)` outranks every other verdict and voids the entire run, and
   HEAD moves for reasons that are not a peer merge: your OWN `git commit`
   counts, and the tree lock NEVER covers that. Your own loop's turn-end
   iteration-push merge is held off ONLY while the run holds a LIVE lock under
   your sid (g-115-9827) -- not past its TTL, and not at all for a run whose
   PreToolUse bash-inject hook MISSED: it carries no MIND_SID, so it takes
   no lock while still printing authoritative-looking chunk counts. DO NOT READ
   THAT AS "BACKGROUNDING STRIPS THE INJECTION" -- guard-4048 formed exactly
   that hypothesis and REFUTED it by probe (a backgrounded call measured
   MIND_AGENT present, as did every foreground call): the hook fires PER CALL
   and fails open TRANSIENTLY, so a FOREGROUND launch reaches the same state.
   The remedy is to pass the values, not to avoid `&`, and to pass them
   LITERALLY:
       nohup env MIND_AGENT=<agent> MIND_SID=<sid> STORAGE_BACKEND=local bash core/scripts/run-full-suite.sh > <log> 2>&1 &
   `export MIND_AGENT MIND_SID` IS THE TRAP AND DOES NOTHING (g-115-9183):
   export on an UNSET name creates no variable, so it is a no-op in precisely
   the case that needs it -- while the `export STORAGE_BACKEND=local` beside it
   DOES work, because it carries a value, which is why the whole line reads as
   correct. CONFIRM BY THE LOG DIR, NOT BY THE WARNING GOING QUIET:
   <tmp>/ayoai-suite-run-<agent> means the vars arrived,
   <tmp>/ayoai-suite-run-shared means they did not. Measured 2026-09-06:
   the export form yields -shared, byte-identical to passing nothing at all.
   FIRST, THOUGH: IF THIS BOX HAS A LIVE
   mind_api DAEMON, DO NOT PIN A WORKTREE AT ALL (guard-6394, which
   supersedes the retired guard-5866) -- it is worse
   than the contention it avoids: a worktree run KILLS the fleet's live daemon,
   and every daemon-backed test then fails `REFUSED: recycle/spawn requested
   from inside pytest` -- a large authoritative-looking count that is PURE
   ENVIRONMENT. One-variable pre-registered control (bravo 2026-09-03):
   3 daemon kills + 12 stale-port errors in the worktree vs 0 and 0 for the
   SAME suite/commit/box in the main repo; reproduced alpha 2026-09-04,
   22 failures across 8 files, every one of them environment.
   WHICH PROCESS KILLS IS UNKNOWN (g-115-9602, 2026-09-10). This block named
   mind-api-start.sh _sweep_orphan_daemons; that function has had ZERO
   executable call sites since 8ef51809b8 (2026-05-22), 104 days BEFORE the
   guardrail was written, pinned green by test_daemon_pinned_port_wedge.py --
   and mind_api/state/ is fully gitignored, so a worktree inherits no PID
   files for _force_kill_tree either. The EFFECT is measured; the cause is
   not. Do NOT go fix the sweep, and do not inherit "copying the port cannot
   help" -- that inference rested on the dead mechanism. If you reproduce
   this, capture WHO kills, at kill time. Meanwhile use the daemon-safe
   MAIN-REPO route: STORAGE_BACKEND=local, chunked, `-m 'not
   daemon_integration'`, and simply do not commit while it runs.
   OTHERWISE (no live daemon on this box), remedy: `git worktree add --detach
   /tmp/<name> <sha>`. FIRST copy BOTH gitignored runtime files INTO the
   worktree -- `cp agents/<you>/local-paths.conf` AND `cp
   mind_api/state/daemon.port` (mkdir -p its dir first) -- then run the suite
   THERE exporting MIND_AGENT, MIND_SID, STORAGE_BACKEND=local. TWO copies,
   not one: the daemon.port half was missing from this line until 2026-08-31
   and costs a chunk. Without it every daemon-only test fails
   `daemon not reachable: no mind_api/state/daemon.port`, and the run reports a
   large authoritative-looking failure count that is PURE ENVIRONMENT. Measured
   (bravo, g-115-5979): chunk 00 read 20 failed / 4486 passed, all 20 in
   ONE file; the SAME file gave 28 passed rc=0 in the main repo and 28 passed
   rc=0 in the worktree once the port was copied in. The file holds only a port
   number and the daemon listens on localhost, so copying it suffices -- do NOT
   start a second daemon. (guard-5702; sibling of guard-5365, which asks whether
   your CHANGE reached the worktree -- both required, neither implies the
   other.) The conf copy is load-bearing: it is
   GITIGNORED, so a worktree cannot inherit it and WORLD_DIR/META_DIR resolve
   EMPTY -- 0 passed / 106 errors, an INVALID run that reads as a
   catastrophic regression (alpha; zeta 2026-08-27). DO NOT reach
   for MIND_WORLD/MIND_META: this line prescribed exporting them until
   2026-08-27 and THEY CANNOT WORK -- core/scripts/tests/conftest.py pops
   BOTH at module import, deliberately; its own comment says the unset case
   resolves through the conf chain, measured in the MAIN repo where the conf
   EXISTS. A worktree breaks that premise, so the copied conf is the only
   channel surviving collection. That export remedy was itself a guard-2030
   defect -- a correctly-measured diagnosis with an unmeasured remedy beside
   it, believed by adjacency, costing a 30-min run.
   Measured 6 voided runs across 3 agents before this line
   existed (guard-4774, guard-4940, guard-5124).

On an own-cloud box `STORAGE_BACKEND=local` is MANDATORY for any test runner,
including bash aggregators and direct `python3 test_*.py` (guard-955): a
tmp-world write otherwise collides on the PRODUCTION S3 key. And a targeted run
is never sufficient for a deep-code closure claim."""

# What a pytest that is not the runner gets: one line, the heads of the rule
# that apply to a run with no VERDICT line.
TARGETED_NOTE = (
    "pytest is about to run (.claude/rules/run-full-suite-after-deep-code.md): "
    "pin STORAGE_BACKEND=local (guard-955), add "
    '-m "not daemon_integration" beside a live daemon (guard-672), and do not '
    "pipe it, because the pipe's exit code replaces pytest's. A targeted run "
    "does not pay a deep-code closure claim: bash core/scripts/run-scoped-suite.sh "
    "or the full suite does."
)

FULL_SUITE_CONSULT = """\
THIS IS THE EXPENSIVE FORM (3-5h). CONSULT THE LIVE STORE BEFORE YOU LAUNCH.

Everything above is STATIC TEXT baked into core/scripts/_full_suite_imperative.py.
It carries only what someone hand-added to it, so a guardrail measured YESTERDAY
is not in it yet -- the text cannot tell you what it is missing, and it looks
equally authoritative either way. Two retrieval queries close that gap, because
retrieve.sh reads the store as it is right now. Run BOTH (subject, then
mechanism -- code-review-protocol.md step 4; a subject query systematically
misses guardrails indexed on the METHOD):

  bash core/scripts/retrieve.sh --category "running the full test suite on this box" --depth shallow --include-framework
  bash core/scripts/retrieve.sh --category "<the METHOD you are about to use: pinned worktree / background / chunked / solo>" --depth shallow --include-framework

Read the hits before launching, not after triaging. --include-framework is
REQUIRED: without it the response carries no framework_rules key at all.

MEASURED COST OF SKIPPING THIS (alpha, 2026-09-04): guard-5866 landed
2026-09-03 and had not yet been hand-added above. A pinned-worktree launch on a
box with a live daemon produced 111 failures, an unknown fraction manufactured
by the METHOD rather than by the code. Three runs, ~8h of wall clock, no valid
verdict -- and the second query above is the one that would have returned it."""

GRADLE_IMPERATIVE = """\
A gradle command is about to run (.claude/rules/run-full-suite-after-deep-code.md):

1. A `--tests` run that reports ZERO tests executed is a FAILED measurement,
   not a pass. Read the executed-test count before concluding anything --
   "BUILD SUCCESSFUL" with 0 selected tells you nothing about the code.
2. Closing a deep goal needs the FULL suite (`./gradlew test --no-daemon`), not
   `--tests <ChangedTestClass>`. The full run is what catches symmetry and
   contract tests in OTHER classes -- the canonical regression shipped exactly
   that way."""


def _module_target(rest):
    """The argument to `-m`, or "" when there is no module form.

    Keeps `python3 -c "print('pytest')"` from firing: only `-m pytest` counts.
    """
    for i, token in enumerate(rest):
        if token == "-m" and i + 1 < len(rest):
            return rest[i + 1]
        if token.startswith("-m") and len(token) > 2:
            return token[2:]
    return ""


def statement_heads(command):
    """Yield (head_token, remaining_tokens) per top-level statement, with env
    assignments and wrapper commands stripped.

    Deliberately NOT quote-aware. A quote-aware splitter is the right tool for a
    gate that REFUSES -- see `split_top_level` in trailing-echo-exit-gate.py,
    which returns None on unbalanced quotes precisely so its caller can fail
    open. Here a mis-split can only cost or spare one advisory, so the simpler
    function, whose behaviour a reader can predict without running it, wins.
    """
    for statement in _SEPARATOR_RE.split(command):
        tokens = statement.strip().split()
        i = 0
        while i < len(tokens) and (
            _ASSIGNMENT_RE.match(tokens[i]) or tokens[i] in _WRAPPERS
        ):
            i += 1
        if i < len(tokens):
            yield tokens[i], tokens[i + 1:]


def matched_families(command):
    """Return the trigger families INVOKED by `command`, deduplicated, in a
    stable order."""
    if not isinstance(command, str):
        return []
    found = set()
    for head, rest in statement_heads(command):
        if _FRAMEWORK_HEAD_RE.match(head):
            found.add("framework")
            if _FULL_SUITE_HEAD_RE.match(head):
                found.add("full_suite")
        elif _PYTHON_HEAD_RE.match(head) and (
            # `python3 -m pytest ...`
            "pytest" in _module_target(rest)
            # `py -3 core/scripts/run-full-suite.py --triage` -- the runner has
            # a .py entry point as well as the .sh wrapper, and the triage path
            # is normally reached through it.
            or any(_FRAMEWORK_HEAD_RE.match(tok) for tok in rest)
        ):
            found.add("framework")
            # Same interpreter form, but only when the RUNNER is the target --
            # `python3 -m pytest core/scripts/tests` is not the expensive form.
            if any(_FULL_SUITE_HEAD_RE.match(tok) for tok in rest):
                found.add("full_suite")
        elif _GRADLE_HEAD_RE.match(head):
            found.add("gradle")
    return [f for f in ("framework", "full_suite", "gradle") if f in found]


def build_message(families):
    parts = []
    if "framework" in families:
        parts.append(FRAMEWORK_IMPERATIVE if "full_suite" in families else TARGETED_NOTE)
    if "full_suite" in families:
        parts.append(FULL_SUITE_CONSULT)
    if "gradle" in families:
        parts.append(GRADLE_IMPERATIVE)
    return "\n\n".join(parts)


# --------------------------------------------------------------------------
# The one DENY: a worker Body launching the Mind full suite when its checkout
# carries no framework change of its own.
#
# Measured 2026-11-27 on one worker Body: two launches in one day, about 6.5
# Body-hours, for a goal whose code lived in a product repo (both PRs already
# merged) while its Mind checkout differed from origin/main only in agent
# state. The advisory above cannot prevent that: a PreToolUse allow's text
# reaches the model with the tool result (rb-100396), after the run started.
#
# Narrower than matched_families on every axis, because this one REFUSES:
#   * a worker Body only: the clause bash-agent-inject.py prepends on that path
#     (WORKER_MARKER). On the sequential harness each hook sees the previous
#     hook's rewrite, so the marker is in the command this gate reads;
#   * a real launch only (launch_plan): quote-aware, heredoc bodies and
#     comments dropped, the runner's no-run flags exempt, never a mention;
#   * git saying no positively (framework_change_state is False). A git that
#     cannot answer returns None and refuses nothing.
# NO_CHANGE_OVERRIDE anywhere in the command lets the run through.

NO_CHANGE_OVERRIDE = "FULL_SUITE_NO_CHANGE_OK"

# What bash-agent-inject.py writes into a worker Body's command (its
# body_clause). The test suite checks that file still carries this text.
WORKER_MARKER = "export BODY_ROLE=worker;"

# The paths whose change the Mind full suite exists to test: the code under
# its three testpaths, the skills and rules, and the files that decide what it
# collects and imports.
FRAMEWORK_PATHSPECS = (
    "core", "mind_api", ".claude", "CLAUDE.md", "pytest.ini", "conftest.py",
    "requirements.txt",
)

# An untracked file is the checkout's own change only while it is new. Measured
# 2026-11-28 on one worker Body: three untracked core/scripts files, 15 and 30
# days old and left by units long closed, read as a change at every launch, so
# a routine unit that had edited nothing waited 3.2 hours on the suite. A day
# covers a unit that adds a file and then runs the suite; an older one is a
# leftover.
UNTRACKED_FRESH_S = 24 * 3600

NO_CHANGE_REFUSAL = """\
REFUSED: the Mind full suite (3 to 5 hours) has nothing of yours to test.

This is a worker Body, and git shows no change of its own under core/,
mind_api/, .claude/, CLAUDE.md, pytest.ini, conftest.py or requirements.txt in
the checkout this runner would test: no commit that origin/main lacks, nothing
uncommitted, and nothing untracked from the last day (an older untracked file
is a leftover from a closed unit). The run would only re-test origin/main.

- A product-repo change: run that repo's own suite, in that repo (package.json:
  npm test; gradlew: ./gradlew test --no-daemon; pytest: python3 -m pytest).
- A world/scripts change, which git cannot see: source core/scripts/_paths.sh &&
  STORAGE_BACKEND=local python3 -m pytest "$WORLD_PATH/scripts/tests"
- A Mind change: make it first; bash core/scripts/run-scoped-suite.sh is then
  the fast tier.
- If you still need this run (a baseline, or a change already on origin/main),
  put FULL_SUITE_NO_CHANGE_OK="<why>" in front of the command."""

_PUNCT = ";&|()<>\n"
_HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_RUNNER_SH_RE = re.compile(r"(?:^|/)run-full-suite\.sh$")
_RUNNER_PY_RE = re.compile(r"(?:^|/)run-full-suite\.py$")
_SHELLS = frozenset({"bash", "sh", "zsh"})
_INTERPRETER_RE = re.compile(r"^(?:python3?(?:\.\d+)?|py)(?:\.exe)?$")
_LAUNCH_WRAPPERS = frozenset(
    {"sudo", "env", "nohup", "time", "nice", "stdbuf", "command", "exec", "setsid", "timeout"}
)
# Wrapper options that take a value (nice -n 10, env -u NAME, timeout -k 5 ...).
_WRAPPER_VALUE_OPTS = frozenset({"-n", "-u", "-g", "-p", "-s", "-k", "--signal", "--kill-after"})
_CHDIR_OPTS = frozenset({"-C", "--chdir"})
_KEYWORDS = frozenset({"{", "}", "!", "if", "then", "else", "elif", "do", "while", "until"})
_CD_HEADS = frozenset({"cd", "pushd", "popd"})
# Runner arguments that start no suite: run-full-suite.sh answers -h/--help and
# --print-out-dir without a run, and --triage only re-reads a prior run's logs.
_NO_RUN_FLAGS = frozenset({"-h", "--help", "--print-out-dir", "--triage"})


def is_worker_command(command):
    return isinstance(command, str) and WORKER_MARKER in command


def _strip_heredoc_bodies(command):
    """Drop every heredoc body: its lines are data, not statements."""
    out, pending = [], []
    for line in command.split("\n"):
        if pending:
            if line.strip() == pending[0]:
                pending.pop(0)
            continue
        out.append(line)
        pending = [m.group(2) for m in _HEREDOC_RE.finditer(line)]
    return "\n".join(out)


def _strip_comments(text):
    """Drop `#` comments (an unquoted `#` that starts a word), keeping the newline."""
    out, i, n, quote = [], 0, len(text), None
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(text[i:i + 2])
                i += 2
                continue
            if c == quote:
                quote = None
        elif c == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        elif c in "'\"":
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t\n;&|()"):
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _statements(command):
    """Each simple command as a token list, redirection targets dropped.
    Raises ValueError on text shlex cannot split (unbalanced quotes)."""
    lex = shlex.shlex(_strip_comments(_strip_heredoc_bodies(command)), posix=True,
                      punctuation_chars=_PUNCT)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    stmt, skip_next = [], False
    for tok in lex:
        if tok and set(tok) <= set(_PUNCT):
            redirect = "<" in tok or ">" in tok
            if not redirect or set(tok) & set(";\n|()"):
                if stmt:
                    yield stmt
                stmt = []
            skip_next = redirect
            continue
        if skip_next:
            skip_next = False
            continue
        stmt.append(tok)
    if stmt:
        yield stmt


def _program(stmt):
    """(argv, moved) of one statement, with env assignments, keywords, wrappers and
    their options stripped. moved is True when a wrapper changes directory."""
    i, moved = 0, False
    while i < len(stmt):
        tok = stmt[i]
        base = os.path.basename(tok)
        if _ASSIGNMENT_RE.match(tok) or tok in _KEYWORDS:
            i += 1
            continue
        if base not in _LAUNCH_WRAPPERS:
            break
        i += 1
        while i < len(stmt) and stmt[i].startswith("-"):
            opt = stmt[i]
            if opt in _CHDIR_OPTS or opt.startswith("--chdir="):
                moved = True
            i += 2 if (opt in _WRAPPER_VALUE_OPTS or opt in _CHDIR_OPTS) else 1
        if base == "timeout":
            i += 1  # its DURATION
    return stmt[i:], moved


def _script_operand(head, args):
    """The script file a shell or Python interpreter runs, or None (-c, -m, stdin)."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return args[i + 1] if i + 1 < len(args) else None
        if arg == "-" or not arg.startswith("-"):
            return None if arg == "-" else arg
        if head in _SHELLS:
            if not arg.startswith("--") and set(arg[1:]) & {"c", "n"}:
                return None  # -c / -lc: a command string; -n: read, never run
            if arg in ("-o", "-O"):
                i += 1
        else:
            if arg.startswith("-c") or arg.startswith("-m"):
                return None
            if arg in ("-X", "-W"):
                i += 1
        i += 1
    return None


def _runner_of(argv):
    """The runner path when argv STARTS the full suite, else None."""
    head = os.path.basename(argv[0])
    if head in _SHELLS or _INTERPRETER_RE.match(head):
        target = _script_operand(head, argv[1:])
        runner_re = _RUNNER_SH_RE if head in _SHELLS else _RUNNER_PY_RE
        if target is None or not runner_re.search(target):
            return None
        rest = argv[argv.index(target, 1) + 1:]
    elif _RUNNER_SH_RE.search(argv[0]) or _RUNNER_PY_RE.search(argv[0]):
        target, rest = argv[0], argv[1:]
    else:
        return None
    return None if _NO_RUN_FLAGS & set(rest) else target


def launch_plan(command):
    """(runner, cd targets before it, moved) for the first statement that LAUNCHES
    the full suite, or None. None also for any text shlex cannot split."""
    if not isinstance(command, str) or "run-full-suite" not in command:
        return None
    cds = []
    try:
        for stmt in _statements(command):
            argv, moved = _program(stmt)
            if not argv:
                continue
            if os.path.basename(argv[0]) in _CD_HEADS:
                cds.append(argv[1] if len(argv) > 1 and argv[0] != "popd" else None)
                continue
            runner = _runner_of(argv)
            if runner is not None:
                return runner, cds, moved
    except ValueError:
        return None
    return None


def full_suite_launch(command):
    return launch_plan(command) is not None


def runner_dir(plan, cwd):
    """The directory of the runner a launch_plan starts, resolved from cwd through
    the plan's cd targets; None when the text cannot tell (~, $VAR, cd -, popd)."""
    runner, cds, moved = plan
    if moved:
        return None
    cur = cwd if isinstance(cwd, str) and cwd else None
    for target in [*cds, runner]:
        if not target or target == "-" or target.startswith("~") or "$" in target or "`" in target:
            return None
        if not os.path.isabs(target):
            if cur is None:
                return None
            target = os.path.join(cur, target)
        cur = os.path.normpath(target)
    return os.path.dirname(cur)


_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                      "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def _git(cwd, args, timeout):
    """stdout of one read-only git call in cwd's checkout (an inherited GIT_DIR and
    its kin would answer for another repo), or None when git cannot answer."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    try:
        proc = subprocess.run(["git", "--no-optional-locks", "-C", cwd, *args],
                              capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def framework_change_state(tree_dir, timeout=3.0):
    """True when the checkout holding tree_dir carries a framework change of its
    own, False when git positively says it carries none, None when git cannot say
    (not a checkout, no origin/main, a timeout). Refuse on False only.

    Commit-based on purpose: `log origin/main..HEAD` lists only commits HEAD has
    and origin/main lacks. A tree diff against origin/main counts everything the
    fleet landed since this checkout last merged (measured 2026-11-27: a worker's
    HEAD 9.5 h behind origin/main), and on worker checkouts, which merge both
    ways, a three-dot diff warns of multiple merge bases and picks one.

    An untracked file counts only while it is younger than UNTRACKED_FRESH_S;
    one that cannot be dated (gone between the listing and the stat) is None.
    """
    top = _git(tree_dir, ["rev-parse", "--show-toplevel"], timeout)
    if not top or not top.strip():
        return None
    top, specs = top.strip(), ["--", *FRAMEWORK_PATHSPECS]
    for args in (["log", "--format=", "--name-only", "origin/main..HEAD", *specs],
                 ["diff", "--name-only", "HEAD", *specs]):
        out = _git(top, args, timeout)
        if out is None:
            return None
        if out.strip():
            return True
    out = _git(top, ["ls-files", "--others", "--exclude-standard", "-z", *specs], timeout)
    if out is None:
        return None
    now = time.time()
    for name in filter(None, out.split("\0")):
        try:
            age = now - os.lstat(os.path.join(top, name)).st_mtime
        except OSError:
            return None
        if age < UNTRACKED_FRESH_S:
            return True
    return False
