#!/usr/bin/env python3
"""Refuse any test that writes WORKING MEMORY for a LIVE fleet agent ().

WHY THIS EXISTS. Three post-state-update-gate test files carried an autouse
fixture that saved, null-wrote, then restored `fresh_eyes_last_fire` for the LIVE
agent `zeta`. Every branch was `except Exception: pass` with no `finally`, so any
crash between neutralize and restore destroyed a real cross-agent signal
permanently and silently. The pattern spread by COPYING: daemon_dispatch
inherited it from mode_only, which inherited it from committed_files_only. Two
instances is what made the family visible; this check is what stops the fourth.

THE ROSTER IS DERIVED AT CHECK TIME, NEVER HARDCODED (guard-1699). A check
pinning "zeta" goes stale the moment an agent is retired or added, and would then
silently test nothing while still reporting green — the exact fixture-rot this
check guards against, reproduced one level up.

WHY THE PREDICATE IS NARROW, and why that is deliberate rather than lax. Setting
MIND_AGENT to a real agent name is COMMON and mostly harmless: 59 of the test
files do it, overwhelmingly for path routing or as a module-level default. A
check on that broad shape would be RED on arrival, and a checklist entry that
fails from the day it lands trains every reader to skim the section it lives in
(the reason g-115-4887 deliberately did NOT ship this check before the fix). So
the predicate requires BOTH halves of the actual defect: a live-roster agent name
AND a working-memory WRITE in the same file.

AST, NOT GREP. A plain grep matches the writer's name inside COMMENTS and
DOCSTRINGS — measured: test_dependent_unblock_windows_path.py merely MENTIONS
wm-append.sh in prose and was a false positive under two successive grep
refinements. Docstrings are excluded structurally here instead.

Exit 0 = clean. Exit 1 = at least one offender (named on stdout). Exit 2 = the
roster could not be derived, which fails LOUD rather than passing vacuously: a
check that cannot see the roster has no opinion and must not report success
(rb-245 — verify the population before trusting a zero). The same exit covers a
population that was never opened: an unrecognised argument, a directory that
does not exist, or a scan that opened no file (g-374-628-a fresh-eyes).

TEST SEAM (g-374-628-a). `--roster a,b` supplies the roster instead of deriving
it, so a test of the PREDICATE needs no daemon: `live_roster()` reads the
daemon-backed team-state-read.sh, which a deployment's pytest run (scratch
RUNTIME_DIR, no spawn from inside a test) cannot reach. The default path is
unchanged and still exits 2 when the roster cannot be derived. The flag is
explicit argv, never ambient, and the report prints the roster as INJECTED so a
run that used it cannot be read as one that derived it. An empty `--roster` is
refused (exit 2) exactly as an empty derived roster is, and so is a name that
is not agent-shaped (a path swallowed because the names were left out).

THE TRANSITIVE WRITER (g-115-6065, guard-6431). Everything above recognises a writer by
its NAME in the test file, so a test that runs a script which pipes to wm-set.sh one level
down names no writer, and this check reported PASS over exactly such a file while the file
advanced the live cadence slots on every run. The writer set is now DERIVED AT CHECK TIME as
the shell scripts that reach a WM writer, and one class of file is gated: it launches one of
them while claiming isolation through BODY_WM_PATH, which cannot reach the daemon behind the
hop, with nothing redirecting the hop (RT_DIR, a DaemonFixture). A file that launches one
and claims nothing is COUNTED as unverified and is not gated. The reasoning and the measured
population are the comment block above transitive_wm_writers.
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580)

PROJECT_ROOT = Path(__file__).resolve().parents[1].parent
TESTS_DIR = PROJECT_ROOT / "core" / "scripts" / "tests"
SCRIPTS_DIR = PROJECT_ROOT / "core" / "scripts"

# --- Every DECLARED testpath, not one ( outcome 4) ----------------
# TESTS_DIR above was the whole scan surface: 1,356 files, while the 145 under
# mind_api/tests and the 21 under core/tests/gates were structurally invisible —
# 166 of 1,522 test files (11%) that this check reported PASS over without ever
# opening. That is the same single-testpath assumption that cost the suite
# runner 1,448 unrun tests in , and it composed with the missing
# daemon route below: the files most likely to write working memory through the
# daemon are exactly the ones under mind_api/tests.
#
# DERIVED AT CHECK TIME, NEVER HARDCODED — the third member of this module's
# derive-don't-pin family, alongside the roster (guard-1699) and the wm.py write
# vocabulary. A pinned list goes stale the moment pytest.ini grows a testpath,
# and would then report PASS over a directory nobody is scanning: the vacuous
# green this module exists to prevent, reproduced one axis over.
PYTEST_INI = PROJECT_ROOT / "pytest.ini"


def declared_testpaths() -> list[Path]:
    """The testpaths pytest itself collects, read from pytest.ini.

    Raises so main() can fail LOUD (exit 2) rather than silently narrowing to
    one directory. A check that cannot see its own scan surface has no opinion
    about what is in the directories it did not open.
    """
    try:
        raw = PYTEST_INI.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RuntimeError(f"could not read {PYTEST_INI}: {exc}") from exc

    paths: list[Path] = []
    in_block = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("testpaths"):
            in_block = True
            # `testpaths = a b` on one line is legal INI too.
            _, _, inline = stripped.partition("=")
            for tok in inline.split():
                paths.append(PROJECT_ROOT / tok)
            continue
        if in_block:
            # The block ends at the first line that is not an indented value:
            # a new key, a section header, or a blank/comment at column 0.
            if not line[:1].isspace() or not stripped:
                in_block = False
                continue
            if stripped.startswith("#"):
                continue
            paths.append(PROJECT_ROOT / stripped)

    existing = [p for p in paths if p.is_dir()]
    if not existing:
        raise RuntimeError(
            f"{PYTEST_INI} declared no existing testpaths — the scan surface is "
            "underivable, so every unscanned directory would read as clean"
        )
    return existing


def _nodes(tree: ast.AST) -> list[ast.AST]:
    """ast.walk(tree), done once per tree and kept on it: one file is read about ten times over
    below, and the walk costs more than what is done with it."""
    nodes = getattr(tree, "_all_nodes", None)
    if nodes is None:
        nodes = tree._all_nodes = list(ast.walk(tree))
    return nodes


WM_WRITER_NAMES = {"WM_SET_SH", "WM_APPEND_SH"}
WM_WRITER_PATHS = ("wm-set.sh", "wm-append.sh")

# --- The DAEMON HTTP route ( outcome 5) ---------------------------
# wm-set.sh / wm-append.sh are daemon-only: they are `rt_call POST /v1/wm/set`
# with no Python CLI fallback. So the production write route is an HTTP call,
# and a test that makes that call directly wrote working memory while both
# halves of this check's vocabulary — the two wrapper basenames and the wm.py
# subprocess shape — saw nothing. 8 real test files use it.
WM_HTTP_ROUTE_PREFIX = "/v1/wm/"

# --- The redirect that makes a live-roster binding SAFE ----------------------
# MIND_AGENT_DIR points the writer at a throwaway agent dir, so a test may bind
# a live-roster name and still be harmless — mind_api/tests/test_runtime_wm_write.py
# does exactly that (MIND_AGENT="alpha" at :676 beside MIND_AGENT_DIR at :677).
# Before this, the check contained ZERO occurrences of MIND_AGENT_DIR, so that
# file's safety was INCIDENTAL to the check rather than verified by it — and
# widening the scan to mind_api/tests without this predicate would have turned
# the check red on arrival against a correct test, which is precisely the
# "fails from the day it lands" failure this module's header warns about.
#
# Exemptions are COUNTED and REPORTED, never silent: a suppression nobody can
# see is indistinguishable from a population that was never there (guard-2352).
AGENT_DIR_REDIRECT_ENV = "MIND_AGENT_DIR"
# The lever that reaches a DAEMON hop (): the wrappers read RT_DIR to find which
# daemon to call, so pointing it at a tmp dir whose daemon.port names a fake redirects every
# request. guard-1547 measured RT_DIR as the load-bearing one for the wrapper path.
RT_DIR_REDIRECT_ENV = "RT_DIR"

# The second isolation mechanism: the suite's in-process daemon over a TMP
# project root. It is how the HTTP route above is exercised hermetically, so
# recognising the route without recognising this flags correct tests — measured
# on arrival against test_wm_lock_spans_read_write_g115_8667.py and
# test_wm_lost_update_no_stall_g115_8536.py, both of which document their own
# hermeticity ("never [touches] the live world") and were right.
DAEMON_FIXTURE_NAME = "DaemonFixture"

# --- The wm.py DIRECT route () -------------------------------------
# The two wrappers above were the whole writer vocabulary, so a test that spawns
# `python wm.py set <slot>` wrote a LIVE agent's working memory while this check
# reported PASS over it — for at least two days, re-corrupting alpha's WM on
# every suite run (lock_stress_a/b/c, update_count 3/4/1). Both halves of the
# predicate failed at once: the route was unrecognised AND the agent name was
# invisible, because it is bound as `os.environ.get("MIND_AGENT", "bravo")` —
# a Call, so the literal sat in an argument the `bound` collector never read.
#
# THE VOCABULARY IS DERIVED AT CHECK TIME, NEVER HARDCODED — the same rule the
# roster follows, and for the same reason. A frozen list goes stale the moment
# wm.py grows a subcommand, and would then classify a real write as "not a
# write" while still printing PASS: the vacuous green this module exists to
# prevent, reproduced one level down. Only `ages` is read-only; everything else
# wm.py exposes mutates, so the read-only set is what we enumerate and the
# write set is the remainder (fail-safe direction — a NEW subcommand counts as
# a writer until someone deliberately says otherwise).
WM_READONLY_SUBCOMMANDS = {"ages"}


def wm_write_subcommands() -> set[str]:
    """wm.py's mutating subcommands, parsed from its own CLI declaration.

    Raises so main() can fail LOUD (exit 2) rather than scan with an empty
    vocabulary — a check that cannot see what a write LOOKS like has no opinion
    about whether one happened, exactly as a check that cannot see the roster
    has no opinion about who was written to.
    """
    wm_py = PROJECT_ROOT / "core" / "scripts" / "wm.py"
    try:
        tree = ast.parse(wm_py.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError) as exc:
        raise RuntimeError(f"could not parse {wm_py}: {exc}") from exc
    names: set[str] = set()
    for node in _nodes(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_parser" and node.args):
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                names.add(first.value)
    if not names:
        raise RuntimeError(
            "wm.py declared no add_parser subcommands — the write vocabulary is "
            "underivable, so every write route would read as unrecognised"
        )
    writes = names - WM_READONLY_SUBCOMMANDS
    if not writes:
        raise RuntimeError(
            f"every wm.py subcommand {sorted(names)} is classified read-only — "
            "WM_READONLY_SUBCOMMANDS is stale and this check would pass vacuously"
        )
    return writes

# --- The TRANSITIVE writer (, guard-6431) ---------------------------
# Everything above recognises a writer by its NAME in the test file. A test that runs
# fresh-eyes-record-tick.sh names no writer: that script's own code pipes to wm-set.sh
# (fresh-eyes-record-tick.sh), one script below anything the AST scan reads. This check
# reported PASS over exactly that file, 2,270 files scanned, while the file advanced the LIVE
# cadence slots on every run (observed on two boxes: a canary slot seeded, one file run, the
# canary gone).
#
# That file's isolation was BODY_WM_PATH and STORAGE_BACKEND=local. A daemon-routed writer is
# performed by the DAEMON, a separate process with its own environment, so neither reaches it.
# The hop hands it the agent name, the session id and the tenant and nothing else
# (the headers _runtime.sh and _rt.py build), so the only test-side levers
# that reach it are the one that picks WHICH daemon the wrapper talks to (RT_DIR, guard-1547)
# and an in-process daemon over a tmp root (DaemonFixture).
#
# THE WRITER SET IS DERIVED AT CHECK TIME, NEVER LISTED, for the reason the roster and
# wm.py's verbs are (guard-1699): a listed set goes stale when a script starts or stops
# reaching a writer, and the check keeps printing PASS. It is the shell scripts under
# core/scripts whose own code lines name a WM writer (a wrapper, a /v1/wm/ write route, a
# wm.py write verb), closed over the scripts that name one of those. Whole-line comments and
# the help text a bare cat prints never count (_shell_code_lines).
#
# A FILE LAUNCHES A WRITER SCRIPT WHEN ITS NAME REACHES THE ARGV OF A SPAWN CALL, directly or
# through a variable (an assignment, a loop, a parametrize). Naming one is not launching it:
# most test files that name one READ its source, install a stub of it, or hand its command
# text to a hook on stdin, and none of those reaches the daemon. A launch made through a
# helper that lives in another module is not seen.
#
# THE GATED CLASS IS NARROW, AND THE NARROWING IS MEASURED ( unit 22). Launching
# is not itself the defect; the CLAIM is. A file that launches one and sets BODY_WM_PATH,
# the lever guard-862 tells a test author to use, believes its write is redirected, and for
# these scripts it is not: an author reaches this by following the framework's own advice,
# and it is the specimen's whole shape. A file that launches one and claims nothing is
# COUNTED (unverified) and not gated: nobody has measured that those write live state, and a
# gate over unmeasured files is red on arrival, which is how this module's first predicate
# came to be a conjunction. The numbers and the hand classification are in the unit's
# deposit (world/audit-reports//).
WM_DECOY_ENV = "BODY_WM_PATH"

_SPAWN_ATTRS = frozenset({"run", "Popen", "check_output", "check_call", "call"})
# What reading a path yields is DATA about the file, never the file: it carries no script name.
_CONTENT_ATTRS = frozenset({"read_text", "read_bytes", "read", "readlines", "exists", "is_file",
                           "is_dir", "stat", "open"})
_INSTALL_ATTRS = frozenset({"write_text", "write_bytes", "touch", "chmod", "symlink_to"})
_SEGMENT_SPLIT = re.compile(r"\||&&|;|\n")
_ENV_ASSIGN = re.compile(r"[A-Za-z_]\w*=\S*")
_UNPARSED = object()


def _name_re(name: str) -> "re.Pattern[str]":
    """name as a WHOLE token: verified-wm-set.sh does not contain wm-set.sh."""
    return re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])")


def transitive_wm_writers(scripts_dir: Path, write_subcommands: set[str]) -> dict[str, str]:
    """Shell scripts under scripts_dir that reach a working-memory write: name -> why.

    DIRECT: a code line names a WM writer wrapper, a /v1/wm/<write-verb> route or
    "wm.py <write-verb>". TRANSITIVE: a code line names a script already in the set, closed
    to a fixpoint. Raises so main() can fail LOUD (exit 2): a check that cannot see what
    reaches a writer has no opinion about whether a test launched one, exactly as it has none
    about a roster it could not derive.
    """
    code: dict[str, str] = {}
    for p in sorted(scripts_dir.glob("*.sh")):
        try:
            code[p.name] = "\n".join(
                _shell_code_lines(p.read_text(encoding="utf-8", errors="replace")))
        except OSError as exc:
            raise RuntimeError(f"could not read {p}: {exc}") from exc
    direct = [_name_re(w) for w in WM_WRITER_PATHS]
    if write_subcommands:
        verbs = "|".join(re.escape(v) for v in sorted(write_subcommands))
        direct.append(re.compile(re.escape(WM_HTTP_ROUTE_PREFIX) + rf"(?:{verbs})\b"))
        direct.append(re.compile(rf"wm\.py\s+(?:{verbs})\b"))
    writers = {n: "names a WM writer" for n, c in code.items()
               if any(rx.search(c) for rx in direct)}
    changed = True
    while changed and writers:
        changed = False
        # ONE alternation per round, not one search per known writer per script: that cost
        # 1.4 s over 700 scripts (26,832 searches), and every run of the check pays it.
        callee_rx = re.compile(
            r"(?<![\w.-])(" + "|".join(re.escape(w) for w in sorted(writers, key=len, reverse=True))
            + r")(?![\w-])")
        for n, c in code.items():
            if n in writers:
                continue
            hits = {m.group(1) for m in callee_rx.finditer(c)}
            if hits:
                writers[n] = f"calls {min(hits)}"
                changed = True
    if not writers:
        raise RuntimeError(
            f"no shell script under {scripts_dir} reaches a working-memory write, so the "
            "transitive vocabulary is underivable and every launch would read as harmless"
        )
    return writers


# Two string literals side by side, or a line continued inside one: the AST holds ONE value
# where the text holds two pieces.
_LITERAL_SEAM = re.compile(
    r"""["'](?:\s|\\\n|\#[^\n]*\n)*[rRbBuUfF]{0,2}["']|\\\n""")
_DIRECT_WRITER_TOKENS = (*sorted(WM_WRITER_NAMES), *WM_WRITER_PATHS, "wm.py", WM_HTTP_ROUTE_PREFIX)


def _can_be_reported(text: str, writers: dict[str, str]) -> bool:
    """False when neither analysis below can say anything about a file with this text.

    Decided on the TEXT, before the parse. Parsing and walking every test file was nearly all
    of this check's time, and the entry-check lane cut it off at its limit before it gave a
    verdict, while about one file in ten names a writer at all. Each half is a condition the
    analysis itself needs, never a guess about what a file is for:

      analyze             a direct writer is named
      analyze_transitive  a derived writer script is named in the text, and the spawn call is
                          written subprocess.<attr>

    A direct writer's name split over adjacent literals is one string to the AST, so the text
    is also read with those seams closed. One spelled with escape sequences is not seen.
    """
    if any(n in text for n in _DIRECT_WRITER_TOKENS):
        return True
    if "subprocess" in text and any(n in text for n in writers):
        return True
    closed = _LITERAL_SEAM.sub("", text)
    return any(n in closed for n in _DIRECT_WRITER_TOKENS)


def _parse(path: Path, writers: dict[str, str] | None = None):
    """(tree, docstring ids, comparison-operand ids, source text), or None when the file does
    not parse, or when writers is given and _can_be_reported rules the file out.

    Parsed ONCE per file and handed to both analyses: the scan is most of this check's
    wall time and the precheck lane that runs it has a budget.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        if writers is not None and not _can_be_reported(text, writers):
            return None
        tree = ast.parse(text)
    except SyntaxError:
        return None
    return tree, _docstring_nodes(tree), _compare_operand_nodes(tree), text


def _names_env(tree: ast.AST, docs: set[int], key: str,
               compared: frozenset[int] | set[int] = frozenset()) -> bool:
    """True when the file names the environment variable key: as a keyword
    (dict(os.environ, KEY=...)) or as a string equal to it, which is how a dict key, a
    subscript (env["KEY"] = ...) and monkeypatch.setenv("KEY", ...) all spell it. PRESENCE is
    the predicate, not the value: the value is a fixture path no static read can resolve
    (guard-1802). A string that is a direct operand of a comparison (assert "KEY" not in text)
    checks what a message SAYS and is skipped when the caller passes the comparison operands."""
    for node in _nodes(tree):
        if isinstance(node, ast.Call):
            if any(kw.arg == key for kw in node.keywords):
                return True
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docs and id(node) not in compared
                and node.value == key):
            return True
    return False


def _names_daemon_fixture(tree: ast.AST) -> bool:
    return any(
        (isinstance(n, ast.Name) and n.id == DAEMON_FIXTURE_NAME)
        or (isinstance(n, ast.Attribute) and n.attr == DAEMON_FIXTURE_NAME)
        for n in _nodes(tree)
    )


def _hop_isolation_reason(tree: ast.AST, docs: set[int], compared: set[int]) -> str | None:
    """What redirects the DAEMON hop, and nothing else: RT_DIR or a DaemonFixture.

    Narrower than _isolation_reason on purpose. MIND_AGENT_DIR and BODY_WM_PATH live in the
    test's own process tree, and the daemon behind the hop is handed neither (see above), so a
    file that sets only those has isolated nothing a daemon-routed writer can reach.
    """
    if _names_env(tree, docs, RT_DIR_REDIRECT_ENV, compared):
        return RT_DIR_REDIRECT_ENV
    if _names_daemon_fixture(tree):
        return DAEMON_FIXTURE_NAME
    return None


def _command_position_writer(text: str, writers: dict[str, str]) -> str | None:
    """The derived writer script a string would RUN, or None.

    The script must sit at command position in some segment of the string: bare
    ("fresh-eyes-record-tick.sh"), path-qualified, behind bash or sh, behind VAR=value
    prefixes, or after a pipe, && or ;. A sentence that merely mentions the name
    ("see x.sh for details") does not run it.
    """
    for segment in _SEGMENT_SPLIT.split(text):
        tokens = segment.split()
        while tokens and _ENV_ASSIGN.fullmatch(tokens[0]):
            tokens = tokens[1:]
        if tokens and tokens[0] in ("bash", "sh"):
            tokens = tokens[1:]
            flags = []
            while tokens and tokens[0].startswith("-"):
                flags.append(tokens[0])
                tokens = tokens[1:]
            if "-n" in flags:
                continue    # bash -n only PARSES the script
        if tokens:
            name = tokens[0].rsplit("/", 1)[-1]
            if name in writers:
                return name
    return None


def _argv_exprs(tree: ast.AST) -> list[ast.AST]:
    """The ARGV expression of every spawn call: the first argument of subprocess.run / Popen /
    check_output / check_call / call. The env=, input= and cwd= arguments are not argv: a hook
    test that feeds command text to a hook on stdin does not run that command."""
    out: list[ast.AST] = []
    for node in _nodes(tree):
        fn = node.func if isinstance(node, ast.Call) else None
        if (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                and fn.value.id == "subprocess" and fn.attr in _SPAWN_ATTRS):
            out.extend(node.args[:1] or [kw.value for kw in node.keywords if kw.arg == "args"])
    return [a for a in out if not _is_syntax_check(a)]


def _is_syntax_check(argv: ast.AST) -> bool:
    """An argv list carrying -n is bash -n: it parses the script and never runs it."""
    return (isinstance(argv, (ast.List, ast.Tuple))
            and any(isinstance(e, ast.Constant) and e.value == "-n" for e in argv.elts))


def _parametrize_names(deco: ast.expr) -> set[str]:
    """The argument names a pytest.mark.parametrize decorator binds: "a,b" or ["a", "b"]."""
    if not (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
            and deco.func.attr == "parametrize" and len(deco.args) >= 2):
        return set()
    spec = deco.args[0]
    if isinstance(spec, ast.Constant) and isinstance(spec.value, str):
        return {n.strip() for n in spec.value.split(",") if n.strip()}
    if isinstance(spec, (ast.List, ast.Tuple)):
        return {e.value for e in spec.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return set()


def _launched_writers(tree: ast.AST, writers: dict[str, str]) -> set[str]:
    """The derived writer scripts this file LAUNCHES: their names reach a spawn call's argv.

    SEEDS are the string constants that put a writer script at command position. A variable
    CARRIES the writer scripts of whatever is
    assigned to it, iterated into it by a for, or bound to it by a parametrize, to a
    fixpoint. A script is launched when a seed or a carrying variable sits inside an argv.
    What a path's CONTENT yields (read_text, exists, stat) is data and carries nothing:
    reading a script's source to pin a line does not run it.
    """
    argv = _argv_exprs(tree)
    if not argv:
        return set()
    # A file the test WRITES (a stub or stand-in installed in a sandbox) is not the script.
    installed: set[str] = set()
    for node in _nodes(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _INSTALL_ATTRS and isinstance(node.func.value, ast.Name)):
            installed.add(node.func.value.id)
    seeds: dict[int, str] = {}
    for node in _nodes(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            name = _command_position_writer(node.value, writers)
            if name is not None:
                seeds[id(node)] = name
    if not seeds:
        return set()
    bindings: list[tuple[set[str], ast.AST]] = []
    for node in _nodes(tree):
        if isinstance(node, ast.Assign):
            bindings.append(({t.id for t in node.targets if isinstance(t, ast.Name)}, node.value))
        elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            bindings.append(({node.target.id}, node.iter))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for deco in node.decorator_list:
                if _parametrize_names(deco):
                    bindings.append((_parametrize_names(deco), deco.args[1]))
    carries: dict[str, set[str]] = {}

    def mentions(expr: ast.AST) -> tuple[set[str], set[str]]:
        """(the writers seeded in expr, the variables it reads): walked once per expression,
        since only what the variables carry changes on the way to the fixpoint."""
        found: set[str] = set()
        names: set[str] = set()
        stack = [expr]
        while stack:
            n = stack.pop()
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr in _CONTENT_ATTRS):
                continue
            if id(n) in seeds:
                found.add(seeds[id(n)])
            elif isinstance(n, ast.Name) and n.id not in installed:
                names.add(n.id)
            stack.extend(ast.iter_child_nodes(n))
        return found, names

    def held(found: set[str], names: set[str]) -> set[str]:
        return found.union(*(carries[n] for n in names if n in carries))

    bound = [(targets, *mentions(value)) for targets, value in bindings]
    changed = True
    while changed:
        changed = False
        for targets, found, names in bound:
            now = held(found, names)
            for t in targets:
                if now - carries.setdefault(t, set()):
                    carries[t] |= now
                    changed = True
    launched: set[str] = set()
    for expr in argv:
        launched |= held(*mentions(expr))
    return launched


def analyze_transitive(path: Path, writers: dict[str, str],
                       parsed: object = _UNPARSED) -> tuple[list[str], str]:
    """(the derived writer scripts this file launches, its verdict).

    none          launches no derived writer script
    hop-isolated  launches one, and RT_DIR or a DaemonFixture redirects the daemon hop
    claimed       launches one and sets BODY_WM_PATH, which no daemon reads (GATED)
    unverified    launches one and claims nothing (counted, never gated)
    """
    if parsed is _UNPARSED:
        parsed = _parse(path)
    if parsed is None:
        return [], "none"
    tree, docs, compared, text = parsed
    if not any(name in text for name in writers):
        return [], "none"
    launched = sorted(_launched_writers(tree, writers))
    if not launched:
        return [], "none"
    if _hop_isolation_reason(tree, docs, compared):
        return launched, "hop-isolated"
    if _names_env(tree, docs, WM_DECOY_ENV, compared):
        return launched, "claimed"
    return launched, "unverified"


# --- Shell surface () ---------------------------------------------
# The .py glob below used to be the whole check, so all 36 shell tests under
# this directory were structurally invisible: not scanned, not parsed, never
# reportable. Measured 2026-09-06 with a LIVE specimen present while the check
# reported PASS — alpha's working memory held `last_strategic_scan_tick =
# "test_value_for_last_strategic_scan_tick"`, seeded by a shell test.
#
# The shell defect has a DIFFERENT SHAPE from the python one, which is why it
# needs its own predicate rather than a wider glob. The python side catches a
# LITERAL binding (`env["MIND_AGENT"] = "zeta"`). A shell test binds nothing:
# it does `source _paths.sh`, which resolves $AGENT_DIR from the AMBIENT
# MIND_AGENT, so it targets whichever live agent happens to be running the
# suite. Ambient is invisible to a literal-binding predicate by construction.
WM_PATH_LITERAL = "working-memory.yaml"
AMBIENT_AGENT_DIR_TOKENS = ("$AGENT_DIR", "${AGENT_DIR}")

# Shell tests that ALREADY carry this defect and have a goal that owns the fix.
# Keyed to the owning goal so the entry is machine-findable (reclaim-routed-work
# rule 4), and VERIFIED NON-STALE in main(): if an allowlisted file stops
# matching the predicate the check FAILS and asks for the entry to be deleted.
# So this cannot rot into permanent suppression the way a bare skip-list does —
# the allowlist retires itself the moment the fix lands
# (learning-philosophy.md rule 5: scar tissue must be removable, and something
# has to notice when it is no longer earning its keep).
SHELL_ALLOWLIST: dict[str, str] = {
    # EMPTY IS THE DESIGNED END STATE, not a gap — see the comment above. An
    # entry lives only while its owning goal's fix is outstanding, and the
    # stale-entry check below is what forces the deletion.
    #
    # It worked: "test-wm-prune-cadence-protection.sh" -> "" was
    # removed 2026-09-06 when that fix landed. The test now seeds a throwaway
    # per-session target (routed by the X-Mind-Sid header) instead of the live
    # agent working memory, so `analyze_shell` stopped matching it and this
    # check FAILED with "the exemption is dead code reading as coverage" until
    # the entry was deleted. That failure is the mechanism, not a defect.
}


def live_roster() -> set[str]:
    """Agent names in the live team-state agent_status roster, at check time."""
    r = subprocess.run(
        bash_cmd(PROJECT_ROOT / "core" / "scripts" / "team-state-read.sh",
                 "--field", "agent_status", "--json"),
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(f"team-state-read failed rc={r.returncode}: {r.stderr[:200]}")
    data = json.loads(r.stdout)
    if not isinstance(data, dict) or not data:
        raise RuntimeError(f"agent_status resolved to an empty/unexpected shape: {type(data).__name__}")
    return set(data.keys())


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out = set()
    for node in _nodes(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                out.add(id(body[0].value))
    return out


def _compare_operand_nodes(tree: ast.AST) -> set[int]:
    """ids of string constants that are DIRECT operands of a comparison.

    `assert "wm-append.sh" in r.stderr` names the writer to check what a message SAYS;
    a membership or equality test cannot invoke it. Excluded structurally, like a
    docstring: test_wrapper_designated_minter.py (g-115-14785) binds `alpha` for path
    routing and asserts that a refusal names wm-append.sh, and was flagged though it
    writes nothing. Only DIRECT operands: a constant inside a call, a list or an
    assignment still counts, which is what keeps ["bash", "wm-append.sh", ...] a write.
    """
    out = set()
    for node in _nodes(tree):
        if isinstance(node, ast.Compare):
            for operand in (node.left, *node.comparators):
                if isinstance(operand, ast.Constant) and isinstance(operand.value, str):
                    out.add(id(operand))
    return out


def _wm_py_write_call(tree: ast.AST, write_subcommands: set[str]) -> bool:
    """True when the file builds an argv that runs a wm.py WRITE subcommand.

    DELIBERATELY NARROWER THAN "mentions wm.py", and the narrowing is measured,
    not guessed (the module docstring's RED-ON-ARRIVAL rule). Of 1,346 python
    tests, 23 mention `wm.py` at all — including `test_wm_body_routing.py`,
    which imports AGENT_DIR purely to ASSERT `wm.wm_path()` and writes only
    under tmp_path. A mention-level predicate flags it on day one. Requiring an
    argv list that references a wm.py path AND carries a write subcommand
    separates them: 3 files build such a list, and only the offender also binds
    a live-roster name.
    """
    if not any(isinstance(n, ast.Constant) and isinstance(n.value, str)
               and n.value.endswith("wm.py") for n in _nodes(tree)):
        return False  # nothing below can name a wm.py path
    wm_py_vars: set[str] = set()
    for node in _nodes(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(c, ast.Constant) and isinstance(c.value, str)
            and c.value.endswith("wm.py") for c in ast.walk(node.value)
        ):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    wm_py_vars.add(tgt.id)

    for node in _nodes(tree):
        if not isinstance(node, (ast.List, ast.Tuple)):
            continue
        refs_wm_py = any(
            (isinstance(e, ast.Name) and e.id in wm_py_vars)
            or (isinstance(e, ast.Constant) and isinstance(e.value, str)
                and e.value.endswith("wm.py"))
            for e in ast.walk(node)
        )
        if refs_wm_py and any(
            isinstance(e, ast.Constant) and e.value in write_subcommands
            for e in ast.walk(node)
        ):
            return True
    return False


def analyze(path: Path, roster: set[str], write_subcommands: set[str],
            parsed: object = _UNPARSED) -> tuple[list[str], str | None]:
    """Return (the live-roster agent names this file binds, if it also writes WM;
    the isolation mechanism that keeps those writes off them, or None).

    A file that does not parse binds nothing here (pytest cannot collect it
    either) but still returns the PAIR main() unpacks: the bare `[]` it used to
    return crashed the whole check with a ValueError (g-374-628-a fresh-eyes).
    """
    if parsed is _UNPARSED:
        parsed = _parse(path)
    if parsed is None:
        return [], None
    tree, docs, compared, _text = parsed

    writes_wm = _wm_py_write_call(tree, write_subcommands)
    bound: set[str] = set()

    for node in _nodes(tree):
        if isinstance(node, ast.Name) and node.id in WM_WRITER_NAMES:
            writes_wm = True
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docs and id(node) not in compared):
            if any(w in node.value for w in WM_WRITER_PATHS):
                writes_wm = True
        # MIND_AGENT bound to a literal: {"MIND_AGENT": "x"} or env["MIND_AGENT"] = "x"
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if (isinstance(k, ast.Constant) and k.value == "MIND_AGENT"
                        and isinstance(v, ast.Constant) and isinstance(v.value, str)):
                    bound.add(v.value)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if (isinstance(tgt, ast.Subscript) and isinstance(tgt.slice, ast.Constant)
                        and tgt.slice.value == "MIND_AGENT"
                        and isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str)):
                    bound.add(node.value.value)
                elif (isinstance(tgt, ast.Name) and tgt.id in ("AGENT", "AGENT_NAME", "TEST_AGENT")
                        and isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str)):
                    bound.add(node.value.value)
        # AMBIENT binding with a live-roster FALLBACK: os.environ.get("MIND_AGENT", "x").
        # The name is the second ARGUMENT of a Call, so every branch above — all of
        # which require `node.value` to be an ast.Constant — steps straight past it.
        # That is how the offender kept a literal live-roster name in plain sight and
        # still measured as binding nothing (). The fallback is the WEAKER
        # half of the hazard, too: under the suite the ambient value wins, so the write
        # follows whoever is bound and the default names a DIFFERENT victim than the
        # one actually corrupted. Collecting it is what makes the file visible at all.
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get" and len(node.args) == 2):
            key, default = node.args
            if (isinstance(key, ast.Constant) and key.value == "MIND_AGENT"
                    and isinstance(default, ast.Constant) and isinstance(default.value, str)):
                bound.add(default.value)

    # The DAEMON HTTP route (outcome 5). Any string naming /v1/wm/<write-verb>
    # is a production working-memory write — the route wm-set.sh itself uses.
    # Derived from the same wm.py vocabulary as the subprocess route, so a new
    # subcommand is recognised on both at once rather than on one of them.
    if not writes_wm:
        for node in _nodes(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docs
                    and WM_HTTP_ROUTE_PREFIX in node.value):
                verb = node.value.split(WM_HTTP_ROUTE_PREFIX, 1)[1].split("?", 1)[0]
                verb = verb.strip("/").split("/", 1)[0]
                if verb in write_subcommands:
                    writes_wm = True
                    break

    if not writes_wm:
        return [], None

    offenders = sorted(bound & roster)
    if offenders:
        isolation = _isolation_reason(tree, docs)
        if isolation:
            # Bound live, but the write cannot reach the live agent — and now
            # VERIFIED so rather than incidentally so.
            return [], isolation
    return offenders, None


def _isolation_reason(tree: ast.AST, docs: set[int]) -> str | None:
    """Name the mechanism that keeps this file's WM writes off the live agent.

    Returns a short reason, or None when nothing isolates the write. A NAME
    rather than a bool because the exemption is reported: a suppression nobody
    can see is indistinguishable from a population that was never there
    (guard-2352), and "1 file exempted" invites the next reader to ask which
    mechanism — which is the question that catches a wrong exemption.

    TWO mechanisms, because there are two in the tree and recognising only the
    first made this check RED ON ARRIVAL against two correct tests
    (measured 2026-09-20 while landing outcome 5):

      * MIND_AGENT_DIR — points the writer at a throwaway agent dir.
        mind_api/tests/test_runtime_wm_write.py binds "alpha" at :676 beside
        this at :677.
      * DaemonFixture   — an in-process daemon over a TMP project root, which
        is how the HTTP route is exercised hermetically.
        test_wm_lock_spans_read_write_g115_8667.py and
        test_wm_lost_update_no_stall_g115_8536.py both do
        `DaemonFixture(world, agent=AGENT)` against a tmp world; the first also
        repoints `_paths.WORLD_DIR` at tmp_path.

    PRESENCE is the predicate, not the value. The value is a fixture path
    (`str(agent_dir)`, a tmp world) that no static read can resolve, so
    requiring a resolvable literal would make the exemption unreachable for
    every real caller — the over-narrow-predicate failure of guard-1802, where
    a live candidate set of zero stood against 28 real goals.

    A THIRD lever, RT_DIR, is recognised as well (g-115-6065): it points the wrappers at a
    different daemon, so a write that goes through the daemon hop cannot reach the live one.
    """
    for key in (AGENT_DIR_REDIRECT_ENV, RT_DIR_REDIRECT_ENV):
        if _names_env(tree, docs, key):
            return key
    if _names_daemon_fixture(tree):
        return DAEMON_FIXTURE_NAME
    return None


# A heredoc that a bare `cat` prints is a usage or help block: text, never code (:
# one usage line naming another script grew the derived writer set from 18 to 212 scripts). A
# heredoc that is piped or written to a file is not matched, so it still counts.
_PRINTED_HEREDOC = re.compile(
    r"""^\s*cat(?:\s+1?>&2)?\s*<<(-?)\s*(["']?)([A-Za-z_]\w*)\2(?:\s+1?>&2)?\s*$""")


def _shell_code_lines(text: str) -> list[str]:
    """Drop whole-line comments and printed help blocks so the predicate cannot match prose.

    Line-leading `#` only. An inline `#` cannot be stripped without a real
    quote-state scanner, and hand-rolling one is how this module's grep
    ancestors produced false positives (see AST, NOT GREP above). The predicate
    below is narrow enough that it does not need one: a comment mentioning the
    WM filename AND $AGENT_DIR on the SAME line is not a shape that occurs.

    The body of a heredoc that a bare `cat` prints is dropped (_PRINTED_HEREDOC). With an
    unquoted delimiter the shell still runs a $( ) or backtick inside it, so those lines are
    kept. A block with no closing delimiter is kept whole: an unsure reading counts.
    """
    lines = text.splitlines()
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.lstrip().startswith("#"):
            continue
        kept.append(line)
        m = _PRINTED_HEREDOC.match(line)
        if m is None:
            continue
        dash, quote, delim = m.groups()
        end = next((j for j in range(i, len(lines))
                    if (lines[j].lstrip("\t") if dash else lines[j]) == delim), None)
        if end is None:
            continue
        if not quote:
            kept.extend(b for b in lines[i:end] if "$(" in b or "`" in b)
        i = end
    return kept


def analyze_shell(path: Path) -> bool:
    """True when a shell test writes a WM path rooted at the AMBIENT agent dir.

    DELIBERATELY NARROW, and measured rather than guessed. Of the 36 shell tests
    in this directory, FOUR touch working memory at all: three name the WM
    filename and one more invokes a WM-writer wrapper. This shape catches the
    ONE that reaches a LIVE agent (`WM_FILE="$AGENT_DIR/session/working-memory.yaml"`
    after `source _paths.sh`) and excludes the other three — two that root their
    agent dir in `mktemp -d` (test-g3-worker-store-rails.sh, `AG="$TMP/agents/zeta"`;
    test-sentinel-clear-guarded.sh, which stubs a writer wrapper inside its own
    $TMP) and one that names the live file only inside a comment
    (test-assert-capture-complete.sh).

    It does NOT flag a bare `wm-set.sh` or `wm-append.sh` mention, and that omission is
    the load-bearing half: the sandboxed stub in test-sentinel-clear-guarded.sh
    has exactly that shape, so a writer-name predicate would be a false positive
    ON ARRIVAL — the precise failure the module docstring above exists to prevent.
    The cost is that a shell test which calls a WM writer under the ambient
    binding WITHOUT naming the path is not covered; no such file exists today.
    """
    try:
        lines = _shell_code_lines(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False
    return any(
        WM_PATH_LITERAL in ln and any(tok in ln for tok in AMBIENT_AGENT_DIR_TOKENS)
        for ln in lines
    )


# The accepted argv, stated once so --help and every refusal print the same set
# (guard-2680: a refusal must enumerate what it accepts, and --help must keep
# working rather than be caught by the arm that refuses everything else).
USAGE = (
    "usage: check-tests-no-live-agent-wm.py [--roster NAME[,NAME...]] [DIR]\n"
    "  --roster NAMES  use these agent names instead of deriving the live roster\n"
    "  DIR             scan this directory instead of the testpaths in pytest.ini\n"
    "  exit 0 clean | 1 offender | 2 the check could not see its population"
)
# What an agent name looks like, so a path or flag that --roster swallowed
# because the names were left out is refused instead of becoming the roster.
AGENT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def main(argv: list[str]) -> int:
    args = list(argv[1:])
    if "-h" in args or "--help" in args:
        print(USAGE)
        return 0
    injected_roster: set[str] | None = None
    if "--roster" in args:
        i = args.index("--roster")
        names = {n.strip() for n in args[i + 1].split(",")} - {""} if i + 1 < len(args) else set()
        del args[i:i + 2]
        if not names:
            print("FAIL: --roster named no agent")
            print("  An empty roster would make this check vacuous; it must not report success.")
            return 2
        malformed = sorted(n for n in names if not AGENT_NAME_RE.fullmatch(n))
        if malformed:
            print(f"FAIL: --roster names that do not look like agent names: {malformed}")
            print("  A path or flag taken as the roster would scan against nobody.")
            return 2
        injected_roster = names
    # Whatever is left must be at most ONE directory. The hand-parse took args[0]
    # as the directory and dropped the rest, so a mistyped flag, the `--roster=a`
    # form or a second directory became (or hid behind) the scan target, and the
    # check printed `scanned: 0` then PASS (-a fresh-eyes).
    stray = [a for a in args if a.startswith("-")] or args[1:]
    if stray:
        print(f"FAIL: unrecognised argument(s): {stray}")
        print(USAGE)
        return 2
    explicit_dir = Path(args[0]) if args else None
    if explicit_dir is not None and not explicit_dir.is_dir():
        print(f"FAIL: {explicit_dir} is not a directory")
        print("  A directory that does not exist holds nothing to check; that must not read as PASS.")
        return 2
    try:
        roster = injected_roster if injected_roster is not None else live_roster()
    except Exception as exc:
        print(f"FAIL: could not derive the live roster — {exc}")
        print("  A check that cannot see its population must not report success.")
        return 2

    # Same fail-loud contract as the roster, one axis over (): the
    # roster says WHO a write could reach, this says what a write LOOKS like.
    # Neither can be missing without the PASS below becoming vacuous.
    try:
        write_subcommands = wm_write_subcommands()
    except Exception as exc:
        print(f"FAIL: could not derive wm.py's write vocabulary — {exc}")
        print("  An unrecognised write route must not read as 'no write happened'.")
        return 2

    # Same fail-loud contract, one level further down: wm.py's verbs say what a write LOOKS
    # like, and this says which scripts REACH one. A test that launches such a script writes
    # working memory without naming a writer ().
    try:
        writers = transitive_wm_writers(SCRIPTS_DIR, write_subcommands)
    except Exception as exc:
        print(f"FAIL: could not derive the transitive WM writers — {exc}")
        print("  A script that reaches a writer one level down must not read as 'no write happened'.")
        return 2

    # Same fail-loud contract, one axis further out (outcome 4): the roster says
    # WHO a write could reach, the vocabulary what a write LOOKS like, and this
    # says WHERE we are entitled to look. A PASS from a check that silently
    # scanned one of three declared testpaths is vacuous over the other two.
    if explicit_dir is not None:
        scan_dirs = [explicit_dir]
    else:
        try:
            scan_dirs = declared_testpaths()
        except Exception as exc:
            print(f"FAIL: could not derive the declared testpaths — {exc}")
            print("  A directory nobody scanned must not read as a directory with nothing in it.")
            return 2

    offenders = []
    scanned = 0
    per_dir: list[tuple[Path, int]] = []
    redirect_exempted = 0
    exempt_reasons: dict[str, int] = {}
    t_launching = 0
    t_isolated = 0
    t_unverified = 0
    t_claimed: list[tuple[Path, list[str]]] = []
    for scan_dir in scan_dirs:
        dir_scanned = 0
        for p in sorted(scan_dir.glob("*.py")):
            scanned += 1
            dir_scanned += 1
            parsed = _parse(p, writers)
            bad, isolation = analyze(p, roster, write_subcommands, parsed)
            if isolation:
                redirect_exempted += 1
                exempt_reasons[isolation] = exempt_reasons.get(isolation, 0) + 1
            if bad:
                offenders.append((p, bad))
            launched, verdict = analyze_transitive(p, writers, parsed)
            if launched:
                t_launching += 1
                if verdict == "hop-isolated":
                    t_isolated += 1
                elif verdict == "claimed":
                    t_claimed.append((p, launched))
                else:
                    t_unverified += 1
        per_dir.append((scan_dir, dir_scanned))

    # What widening the scan surface newly bought, stated as a number rather
    # than asserted (guard-1562: count what newly changes).
    legacy_scanned = next((n for d, n in per_dir if d == TESTS_DIR), 0)
    newly_scanned = scanned - legacy_scanned

    # Shell surface (). Counted separately: folding it into `scanned`
    # would silently change what that number has always meant.
    shell_scanned = 0
    shell_exempted = 0
    shell_offenders: list[Path] = []
    for scan_dir in scan_dirs:
        for p in sorted(scan_dir.glob("*.sh")):
            shell_scanned += 1
            if analyze_shell(p):
                if p.name in SHELL_ALLOWLIST:
                    shell_exempted += 1   # what this check is CURRENTLY suppressing
                else:
                    shell_offenders.append(p)

    # A stale allowlist entry is itself a failure: the fix landed and the
    # exemption is now suppressing nothing while still reading as coverage.
    stale_allowlist = [
        (name, goal) for name, goal in sorted(SHELL_ALLOWLIST.items())
        for d in scan_dirs
        if (d / name).exists() and not analyze_shell(d / name)
    ]

    roster_origin = "INJECTED by --roster, NOT derived" if injected_roster is not None else "derived at check time"
    print(f"roster ({len(roster)}, {roster_origin}): {sorted(roster)}")
    print(f"scanned: {scanned} python file(s) across {len(scan_dirs)} declared testpath(s): "
          + ", ".join(
              f"{d.relative_to(PROJECT_ROOT) if PROJECT_ROOT in d.parents or d == PROJECT_ROOT else d}={n}"
              for d, n in per_dir))
    if explicit_dir is None:
        print(f"newly-scanned vs the former single-testpath scope "
              f"({TESTS_DIR.relative_to(PROJECT_ROOT)}): {newly_scanned} file(s)")
    if exempt_reasons:
        detail = ", ".join(f"{k}={v}" for k, v in sorted(exempt_reasons.items()))
    else:
        detail = "none"
    print(f"isolation-exempted: {redirect_exempted} file(s) bind a live-roster agent "
          f"and write WM, but the write cannot reach it ({detail})")
    print(f"transitive-scanned: {len(writers)} writer script(s) derived at check time; "
          f"{t_launching} file(s) launch one: {t_isolated} hop-isolated, {len(t_claimed)} claim "
          f"isolation they lack, {t_unverified} unverified (counted, not gated)")
    print(f"shell-scanned: {shell_scanned} file(s), "
          f"{shell_exempted} matching but allowlisted to an owning goal")
    if scanned == 0 and shell_scanned == 0:
        # PASS over a population nobody opened is the vacuous green this module
        # exists to prevent: an empty directory, or a declared testpath holding no
        # test file, printed `scanned: 0` then PASS (-a fresh-eyes).
        print("FAIL: the scan opened no file, so there was nothing to check")
        print("  A check that saw an empty population has no opinion and must not report success.")
        return 2
    # Every failing class is REPORTED, then one verdict. An early return per
    # class would hide the others behind whichever happened to be checked
    # first — a report narrower than its own population, which is the defect
    # class this check exists to catch ().
    if offenders:
        print(f"FAIL: {len(offenders)} test file(s) write working memory for a LIVE roster agent:")
        for p, bad in offenders:
            print(f"  - {p.relative_to(PROJECT_ROOT) if PROJECT_ROOT in p.parents else p} -> {bad}")
        print("  Point the fixture at an OFF-ROSTER agent (see g-115-4887 and")
        print("  core/scripts/tests/test_post_state_update_gate_mode_only.py::_isolate_wm_cooldown).")
    if shell_offenders:
        print(f"FAIL: {len(shell_offenders)} shell test(s) write working memory "
              f"rooted at the AMBIENT $AGENT_DIR, i.e. whichever live agent runs them:")
        for p in shell_offenders:
            print(f"  - {p.relative_to(PROJECT_ROOT) if PROJECT_ROOT in p.parents else p}")
        print("  Point the test at a sandbox agent dir (see test-g3-worker-store-rails.sh,")
        print("  which builds AG=\"$TMP/agents/zeta\" under mktemp -d), or add an allowlist")
        print("  entry naming the goal that owns the fix.")
    if stale_allowlist:
        print(f"FAIL: {len(stale_allowlist)} SHELL_ALLOWLIST entr(y/ies) no longer match "
              f"the offender predicate — the fix landed, so the exemption is dead code "
              f"reading as coverage. Delete them:")
        for name, goal in stale_allowlist:
            print(f"  - {name} (was owned by {goal})")
    if t_claimed:
        print(f"FAIL: {len(t_claimed)} test file(s) claim WM isolation with {WM_DECOY_ENV} but launch "
              f"a script that writes WM through the daemon, and nothing redirects the daemon hop:")
        for p, names in t_claimed:
            shown = p.relative_to(PROJECT_ROOT) if PROJECT_ROOT in p.parents else p
            print(f"  - {shown} -> launches {', '.join(names)}")
        print(f"  {WM_DECOY_ENV} does not reach the process that performs the write: for these scripts")
        print("  that is the daemon, which is handed only the agent name, the session id and")
        print(f"  the tenant. Point {RT_DIR_REDIRECT_ENV} at a tmp dir whose daemon.port names a recording")
        print("  fake (guard-1547, g-115-6065), or run the script against a DaemonFixture.")
    if offenders or shell_offenders or stale_allowlist or t_claimed:
        return 1
    print("PASS: no test writes working memory for a live-roster agent.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
