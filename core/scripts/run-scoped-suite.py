#!/usr/bin/env python3
"""run-scoped-suite — impact-scoped verification tier (fast lane).

WHY THIS EXISTS (g-115-9602, standing user directive 2026-09-10, user
verbatim): "We need it much smaller, and self serve for each agent. WE cannot
have each of our agents pausing for 4 hours after each deep goal."

The framework had exactly ONE verification tier: the full suite, ~1,442 files /
~20.4k tests, measured 187 min, mandatory for deep-code closes. Every deep close
either paid that or skipped verification, and the user observed 3-4 agents
running it CONCURRENTLY, each idle-blocked. This runs only the tests that
reference what actually changed.

IT DOES NOT REPLACE THE FULL SUITE. It makes the full run rare instead of
mandatory-and-skipped. `run-full-suite-after-deep-code.md` says when each applies.

── THE VERDICT IS TRI-STATE, AND THAT IS THE LOAD-BEARING PART ────────────────
An empty selection is NOT a pass. Measured 2026-09-10 over 14 real
source-touching commits: 3 of them selected ZERO tests (owncloud-store-enumerate.py
twice, object-store-conformance.py) because no test anywhere references those
files. A scoped runner that runs 0 tests and prints green is worse than no
runner — it manufactures confidence. So:

    PASS         a NON-EMPTY selection ran and every test passed
    FAIL         any test failed or errored
    INCONCLUSIVE the selection was empty, or some changed file mapped to
                 nothing, or a selected test file is main()-style (pytest
                 runs 0 tests from it) — the run proved nothing about those files;
                 or a red run's log names a process the OS refused to start
                 (CONTENTION_MARKERS) — the run proved nothing at all

INCONCLUSIVE names the unmapped files, because "this file has no test that
references it" is the most useful thing this tool can tell you. It is a coverage
finding, not a tool failure. (guard-963 / guard-3351: never emit a clean verdict
over a collection in which nothing was verified.)

── --triage: IS THE FAIL THIS CHANGE'S? (g-115-13120) ──────────────────────────
A FAIL is a property of the SELECTION, not of the change: one standing red in a
commonly selected file used to deny the fast tier to every later change that
selected it (rb-11248). --triage labels every red, in _scoped_triage.py:
pre-existing (re-run alone, the same failure without the change as with it),
owned (an open goal names the test, through run-full-suite.py's ownership join)
and outside the change (nothing the test reaches names a changed file). The
verdict and the exit code stay FAIL, because the tests did fail; the triage
block says whether run-full-suite-after-deep-code.md criterion (a) accepts the
FAIL anyway. What the triage cannot establish reads as not met (it fails
closed); a label it did establish can still be wrong where its reach check is
blind, and criteria (b) to (d) stay the caller's (the blind spots are listed in
_scoped_triage.py). A FAIL that qualifies has first run the selection's
main()-style files through run-invisible-suites.sh, as a PASS does; one that is
red or did not run denies the fast tier.

── SELECTION IS A PATH-REFERENCE MAP, NOT AN IMPORT GRAPH ─────────────────────
This repo's tests mostly do NOT import the code under test — they invoke wrappers
as SUBPROCESSES by path string (test_release.py and test_promote.py import only
stdlib). An import graph would therefore select almost nothing. A changed source
file selects a test file when any of these holds:

    (a) the test text contains the changed file's basename, or its sibling
        wrapper name (foo.py <-> foo.sh, with _ / - normalised both ways)
    (b) the test imports the module stem (`import foo` / `from foo import ...`),
        also at the end of a dotted package path (`from pkg.foo import ...`,
        `import pkg.foo`) or among the names a package import lists
        (`from pkg import a, foo`). Only the bare form matched until 2026-12-15,
        so a package module's tests were left out (g-378-18813: 8 files for one
        mind_api/src module, the test file of the changed function among them)
    (c) the test is named test_<stem>.py or test_<stem>_*.py
    (d) the test loads the file by name: `import_module("<stem>")` or
        `__import__("<stem>")`, the name possibly ending a dotted package path
        (`import_module("pkg.<stem>")`), or, for a hyphen name, the bare name as one
        whole quoted string, which a helper such as `_load("foo-bar")` turns
        into a path. A hyphen name has no import statement, so until (d) a test
        loading it this way was silently left out (g-391-34: 13 files for
        goal-selector.py alone, in a selection that read as complete)

AN EDITED TEST FILE SELECTS ITSELF, and the tests that name it (many tests share
another test file's harness). It has no test of its own to be mapped to, so it is
never unmapped. Until 2026-12-24 it was left out, and --since and the uncommitted
set left it out without a word: a change that broke only its own test read as PASS.

Measured selectivity over those same 14 commits, against a 1,442-file corpus:
median 0.3%, min 0.0%, max 10.0%. The 10.0% case was a 3-file change touching
aspirations.py — a genuine hub, so a wide fan-out there is the map working.

THE MAP IS TEXTUAL, SO IT OVER-SELECTS, AND THAT IS THE SAFE DIRECTION. A test
that merely MENTIONS a path — in a fixture argument, a docstring, a comment — is
selected for it even if it never exercises it. Over-selection costs extra
seconds; under-selection would ship an unverified change. Do not "fix" this by
narrowing to imports: this repo's tests reach their subject by subprocess path
string, so an import-only map selects almost nothing (see above). Measured
in-house: the first version of test_run_scoped_suite.py used a literal
placeholder filename to assert the empty-selection path, and the placeholder
appeared in that file's own source, so the probe self-matched (1 of 1443) and
the empty-selection assertion failed. The test now generates its probe name.

ZERO DEPENDENCIES BY REQUIREMENT. pytest_testmon, coverage, pytest_cov,
pytest_picked and pytest_xdist are all ABSENT on this box (measured, pytest
7.4.4). A coverage- or testmon-based tier would need a dependency installed on
every box, which is a fleet change, not self-serve.

── SAFETY ─────────────────────────────────────────────────────────────────────
* WORKER-BODY SAFE (guard-3375). BODY_WM_PATH is injected into every Bash call
  and the full suite's writes land on the live Body working memory (measured
  destruction 166,024 B -> 8,705 B). This runner writes NOTHING to working
  memory and puts its log outside the synced tree.
* STORAGE_BACKEND=local is forced (guard-955). On an own-cloud box a tmp-world
  write otherwise collides on the PRODUCTION S3 key.
* `-m "not daemon_integration"` (Live-Daemon Exception) so it is safe beside a
  live daemon.
* It takes NO tree lock and needs NO quiet window: it is minutes, not hours, so
  the tree-moved class the full suite fights does not apply. Do not add a lock.

── DELETED FILES: A REFERRER CHECK, NOT A TEST (g-306-847) ────────────────────
A deleted source has no content to test, so "no test references it" could never
be cleared by writing one (a drain read PASS_WITH_GAPS over a removed script that
nothing named, 2026-12-22). What its removal can break is a file that still names
it, so each deletion is checked for referrers across the code tree instead: its
repo path, its file name (unless another file still carries that name) and, for a
module, its import and load forms. The tests that name it are still selected and
run. A deletion that no file names counts as verified; one that a file names is a
gap that lists file:line. A change made only of deletions that no file names is a
PASS with no test run. Telling a deletion from a path that never existed needs
the git history, so a tree with no .git (the drain's snapshot) proves none here.

Exit: 0 PASS | 1 FAIL | 2 INCONCLUSIVE | 3 setup error
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from fnmatch import fnmatch
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Mirrors pytest.ini `testpaths`. Read from the config rather than hardcoded so a
# new test tree joins by being declared there — the same drift that let 1,448
# tests go uncollected for five weeks (run-full-suite-after-deep-code.md
# § "THREE testpaths").
PYTEST_INI = PROJECT_ROOT / "pytest.ini"

# Source roots whose files this tier can map. A change OUTSIDE these is DROPPED
# before selection — it is NOT reported as unmapped. `unmapped` can only ever hold
# files that SURVIVED the filter in main(), because select() never sees the rest.
# This comment said the opposite until 2026-09-13 (). The drops are now
# recorded in `dropped_inputs` so the loss is visible instead of inferred.
SOURCE_PREFIXES = ("core/scripts/", "mind_api/src/", "core/tests/", "world/scripts/")

SOURCE_SUFFIXES = (".py", ".sh")

# A change set found here (--since, or the uncommitted files) names what it drops as well
# (), but only a test, a file at the top or one under these roots: a sync range
# also holds dozens of the agents' own files, and no test is about those.
REPORTED_ROOTS = ("core/", ".claude/", "mind_api/")

# A git hook has no suffix and sits outside those roots, and tests name it by its
# file name, which select() matches like any other file's ().
HOOK_PREFIX = "core/githooks/"

# Tree scanners (): tests that read the WHOLE test or script tree at
# collection, not just a file the change touched. Name-reference selection can
# never reach them, so a fast-tier PASS is silent about them. They are maintained
# as a pytest.ini marker (pytest_marker = `tree_scanner`) rather than a name
# heuristic, per the goal's proposal: one place the runner reads, and the marker
# travels with the file to every consumer. The set is added to every selection
# whose change set holds a source file or a test file under one of these roots, and
# the verdict prints its count so a PASS says what it covered.
TREE_SCANNER_MARKER = "tree_scanner"
TREE_SCANNER_ROOTS = ("core/scripts/", "mind_api/src/", "mind_api/tests/", "core/tests/", "world/scripts/")

# A process the OS refused to start (STATUS_DLL_INIT_FAILED): resource exhaustion,
# which no test failure can forge. Equal to run-full-suite.py CONTENTION_MARKERS,
# pinned by a test. Any marker in a red run's log voids the run (guard-1448,
# guard-7847).
CONTENTION_MARKERS = (
    "3221225794",
    "0xC0000142",
    "git init failed",
    "returned non-zero exit status 3221225794",
)


def _testpaths() -> list[Path]:
    """Read testpaths out of pytest.ini. Fail loud — a wrong root selects nothing."""
    if not PYTEST_INI.exists():
        raise SystemExit(f"[setup] pytest.ini not found at {PYTEST_INI}")
    roots: list[Path] = []
    in_block = False
    for raw in PYTEST_INI.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if line.startswith("testpaths"):
            in_block = True
            after = line.split("=", 1)[1].strip() if "=" in line else ""
            if after:
                roots.append(PROJECT_ROOT / after)
            continue
        if in_block:
            if not line.startswith((" ", "\t")) or not line.strip():
                break
            if line.strip().startswith("#"):
                continue
            roots.append(PROJECT_ROOT / line.strip())
    live = [r for r in roots if r.is_dir()]
    if not live:
        raise SystemExit("[setup] pytest.ini declared no usable testpaths")
    return live


TEST_GLOB = "test_*.py"


def _index_tests(roots: list[Path]) -> dict[Path, str]:
    idx: dict[Path, str] = {}
    for root in roots:
        for t in sorted(root.rglob(TEST_GLOB)):
            try:
                idx[t] = t.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
    return idx


def _is_source(path: str) -> bool:
    """A file this tier can map to tests. A test file is none: an edited one is run itself (main())."""
    return path.startswith(HOOK_PREFIX) or (
        path.startswith(SOURCE_PREFIXES) and path.endswith(SOURCE_SUFFIXES)
        and "/tests/" not in path)


def _find_tree_scanners(idx: dict[Path, str]) -> set[Path]:
    """The tree-scanner set: tests carrying the `tree_scanner` pytest marker.

    The marker is the maintained place the runner reads (g-306-811), not a name
    heuristic — a name heuristic misses whole-tree readers the moment the corpus
    grows, which is exactly the blind spot this closes. A test is a scanner when
    its text carries `pytest.mark.tree_scanner` (or the equivalent
    `pytestmark = [pytest.mark.tree_scanner]`); the declaration lives in the test
    file, so the set travels with the file and needs no second list to keep in sync.
    """
    marker_re = re.compile(rf"pytest\.mark\.{TREE_SCANNER_MARKER}\b")
    return {t for t, txt in idx.items() if marker_re.search(txt)}


def _variants(changed: str) -> tuple[set[str], str]:
    """Literal strings that identify this source file, plus its module stem."""
    p = Path(changed)
    stem = p.stem
    alt = stem.replace("-", "_")
    dash = stem.replace("_", "-")
    names = {p.name, f"{stem}.py", f"{stem}.sh", f"{dash}.py", f"{dash}.sh",
             f"{alt}.py", f"{alt}.sh"}
    return names, alt


def _by_name_re(changed: str) -> "re.Pattern[str]":
    """Rule (d), a load by name. For a hyphen name the quoted bare name is enough,
    since the name is what the loading helper is handed. An underscore name is
    matched only inside the load call: its bare string is too common a word. The
    call may name the module by its dotted package path ("pkg.sub.name")."""
    stem = Path(changed).stem
    pattern = (rf"(?:import_module|__import__)\(\s*['\"](?:[\w.]*\.)?"
               rf"{re.escape(stem.replace('-', '_'))}['\"]")
    if "-" in stem:
        pattern += rf"|['\"]{re.escape(stem)}['\"]"
    return re.compile(pattern)


def _import_re(changed: str) -> "re.Pattern[str]":
    """Rule (b), an import statement. The module may end a dotted package path
    ("from pkg.sub.name import x", "import pkg.sub.name") or be one of the names a
    package import lists ("from pkg.sub import a, name"). Matching only the bare
    "import name" left out every test that reaches a package module those ways: 8
    test files for one such module (g-378-18813)."""
    mod_re = re.escape(Path(changed).stem.replace("-", "_"))
    return re.compile(
        rf"^\s*(?:from|import)\s+(?:[\w.]*\.)?{mod_re}\b"
        rf"|^\s*from\s+[\w.]+\s+import\s*(?:\([^)]*?|[^\n]*?)\b{mod_re}\b",
        re.M)


def select(changed_files: list[str], idx: dict[Path, str]) -> tuple[dict[str, set[Path]], list[str]]:
    """Map each changed file to the test files that reference it.

    Returns (per_file_selection, unmapped). `unmapped` is what makes the verdict
    INCONCLUSIVE — never drop it. An edited test file selects itself too.
    """
    per_file: dict[str, set[Path]] = {}
    unmapped: list[str] = []
    for changed in changed_files:
        names, alt = _variants(changed)
        import_re = _import_re(changed)
        by_name_re = _by_name_re(changed)
        itself = PROJECT_ROOT / changed
        hits: set[Path] = set()
        for t, txt in idx.items():
            if t == itself or any(n in txt for n in names):
                hits.add(t)
                continue
            if import_re.search(txt) or by_name_re.search(txt):
                hits.add(t)
                continue
            if t.name == f"test_{alt}.py" or t.name.startswith(f"test_{alt}_"):
                hits.add(t)
        per_file[changed] = hits
        if not hits:
            unmapped.append(changed)
    return per_file, unmapped


# The code a drain verifies (worker_ref_drain.CODE_PATHS, pinned by a test): a
# journal or an agent note that records history is not a referrer.
REFERRER_ROOTS = ("core", ".claude", "mind_api", "CLAUDE.md", "conftest.py", "pytest.ini")


def _tree_files(root: Path) -> list[Path]:
    """Every file the referrer check reads. In a checkout: git's list, tracked and
    untracked but not ignored (so a log or a cache is not read). In a tree with no
    .git (the drain's snapshot, tracked files only): a walk."""
    if (root / ".git").exists():
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                              *REFERRER_ROOTS], cwd=root, capture_output=True)
        if out.returncode == 0:
            return [root / p.decode("utf-8", "replace") for p in out.stdout.split(b"\0") if p]
    files: list[Path] = []
    for name in REFERRER_ROOTS:
        top = root / name
        if top.is_file():
            files.append(top)
        for d, dirs, names in os.walk(top):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            files += [Path(d) / n for n in names]
    return files


def _referrer_patterns(path: str, names_left: set[str]) -> list["re.Pattern[str]"]:
    """How a file would name the deleted `path`: its repo path; its file name,
    unless a remaining file carries it (a moved file is named by its new home);
    and for a module its import and load forms, rules (b) and (d). A git hook has
    no suffix and a common word for a name, so only its path counts."""
    p = Path(path)
    patterns = [re.compile(re.escape(path))]
    if p.suffix and p.name not in names_left:
        patterns.append(re.compile(rf"(?<![\w-]){re.escape(p.name)}(?!\w)"))
        if p.suffix == ".py":
            patterns += [_import_re(path), _by_name_re(path)]
    if p.suffix == ".py":
        # The full dotted module path, as `python -m` and a patch target string spell it.
        patterns.append(re.compile(rf"(?<![\w.]){re.escape('.'.join(p.with_suffix('').parts))}(?!\w)"))
    return patterns


def find_referrers(root: Path, deleted: list[str]) -> tuple[dict[str, list[str]], int]:
    """Map each deleted source to the `file:line` places that still name it ->
    (referrers, files read). A deleted file has no content to test; a file that
    still names it is what its removal can break (g-306-847). Zero files read
    means nothing was looked at, never that nothing names it (guard-5126)."""
    gone = set(deleted)
    kept = [(f, f.relative_to(root).as_posix()) for f in _tree_files(root) if f.is_file()]
    kept = [(f, rel) for f, rel in kept if rel not in gone]
    names_left = {f.name for f, _ in kept}
    wanted = [(d, Path(d).stem, _referrer_patterns(d, names_left)) for d in deleted]
    hits: dict[str, list[str]] = {}
    scanned = 0
    for f, rel in kept:
        try:
            data = f.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", "replace")
        scanned += 1
        for d, stem, patterns in wanted:
            # Every form holds the stem, or its underscore spelling: skip the rest cheaply.
            if stem not in text and stem.replace("-", "_") not in text:
                continue
            m = next(filter(None, (rx.search(text) for rx in patterns)), None)
            if m:
                hits.setdefault(d, []).append(f"{rel}:{text.count(chr(10), 0, m.end()) + 1}")
    return {d: sorted(at) for d, at in sorted(hits.items())}, scanned


def referrer_text(referrers: dict[str, list[str]], cap: int = 6) -> str:
    return "; ".join(
        f"{d} is still named by {', '.join(at[:cap])}" + (f" (+{len(at) - cap} more)" if len(at) > cap else "")
        for d, at in referrers.items())


def _git(args: list[str]) -> str:
    out = subprocess.run(["git", *args], cwd=PROJECT_ROOT,
                         capture_output=True, text=True)
    return out.stdout


def discover_changed(since: str | None) -> list[str]:
    """Changed files: `--since <ref>` diff, else the uncommitted working set. main() keeps the source and
    test files and names the rest as dropped (REPORTED_ROOTS).

    --no-renames lists a rename's OLD path too: that path is a deletion, and files
    can still name it (g-306-847)."""
    if since:
        raw = _git(["diff", "--name-only", "--no-renames", f"{since}...HEAD"])
        files = [f.strip() for f in raw.splitlines() if f.strip()]
    else:
        # every untracked file by name: git's default names a new folder alone, and the files in it were lost
        raw = _git(["status", "--porcelain", "--no-renames", "--untracked-files=all"])
        files = []
        for line in raw.splitlines():
            if len(line) > 3:
                # porcelain: XY <path>, and renames carry "old -> new"
                path = line[3:].strip()
                if " -> " in path:
                    path = path.split(" -> ", 1)[1]
                files.append(path.strip().strip('"'))
    return [f for f in files if "/" not in f or f.startswith(SOURCE_PREFIXES + REPORTED_ROOTS)
            or fnmatch(Path(f).name, TEST_GLOB)]


def _is_deleted(path: str) -> bool:
    """Gone from the tree and once in its history. A path git never had (a typo, a
    file never committed) is not a deletion and stays a file no test references."""
    return (not (PROJECT_ROOT / path).exists() and (PROJECT_ROOT / ".git").exists()
            and bool(_git(["log", "-1", "--format=%H", "--", path]).strip()))


def _log_dir(agent: str) -> Path:
    """Outside the synced tree, per-agent. NEVER under agents/<agent>/ — a Body's
    working memory lives there and guard-3375 exists because suite writes destroyed
    one (166,024 B -> 8,705 B)."""
    d = Path(tempfile.gettempdir()) / f"ayoai-scoped-run-{agent or 'shared'}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_invisible_delegation(zero_files: list[str], timeout: int) -> tuple[int, str]:
    """Execute zero-test files through run-invisible-suites.sh --files.

    pytest collects 0 tests from a main()-style file, so no pytest invocation
    can ever RUN it — naming it in a gap is recording that this tier never
    executes it (g-115-10962 outcome 2). The invisible runner is the only one
    that can, and its --files mode delegates exactly the given files through
    the same QUARANTINE + per-file-timeout + agent-binding contract as the
    full-enumeration half. bash_cmd per guard-580: never a bare "bash"
    argv[0] (the Windows WSL-stub class); deferred import because the test
    loader (spec_from_file_location) has no core/scripts on sys.path — same
    shape as _shared_tick.py. Returns (rc, output): 0 = every file passed,
    1 = at least one failed, 2 = setup refusal (unbound, missing path,
    unsupported type).
    """
    from _runtime_bash import bash_cmd  # guard-580
    script = PROJECT_ROOT / "core" / "scripts" / "tests" / "run-invisible-suites.sh"
    cmd = bash_cmd(str(script), "--files", *zero_files)
    proc = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True,
                          timeout=timeout)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def run_pytest(test_files: list[Path], log_path: Path, timeout: int) -> tuple[int, str]:
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"   # guard-955 — MANDATORY on an own-cloud box
    env["PYTHONUNBUFFERED"] = "1"
    cmd = [sys.executable, "-u", "-m", "pytest", "-q",
           "-m", "not daemon_integration",
           "-rfEs",  # s:  outcome 3: report skip reasons so a module-level
           # `importorskip` (dep absent on this box) is NAMEABLE in the verdict
           # instead of reading as green. Measured shape 2026-09-27:
           #   SKIPPED [1] <file>:<line>: could not import '<dep>': No module named '<dep>'
           # fE: a bare -rs REPLACES pytest's default fE, so until  the
           # log named no failing test at all; --triage needs the names.
           # The JUnit report is the count: pytest.ini's -q plus this -q print no
           # closing "N failed" line (, measured 2026-10-23).
           f"--junitxml={log_path.with_suffix('.xml')}",
           # Forward slashes, as every path this runner prints ().
           *[p.relative_to(PROJECT_ROOT).as_posix() for p in sorted(test_files)]]
    with log_path.open("w", encoding="utf-8") as fh:
        try:
            rc = subprocess.run(cmd, cwd=PROJECT_ROOT, env=env,
                                stdout=fh, stderr=subprocess.STDOUT,
                                timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            fh.write(f"\n[scoped] TIMEOUT after {timeout}s\n")
            return 124, log_path.read_text(encoding="utf-8", errors="ignore")
    return rc, log_path.read_text(encoding="utf-8", errors="ignore")


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="run-scoped-suite",
        description="Impact-scoped verification tier. Tri-state: "
                    "0 PASS | 1 FAIL | 2 INCONCLUSIVE | 3 setup.")
    # action='extend': a REPEATED --changed accumulates. nargs='+' alone kept only
    # the last repeat, so a mappable last path read PASS over 1 of N ().
    ap.add_argument("--changed", nargs="+", action="extend", metavar="FILE",
                    help="Explicit changed-file list (repo-relative); may be "
                         "repeated, values accumulate. "
                         "Default: the uncommitted working set.")
    ap.add_argument("--since", metavar="REF",
                    help="Derive the changed set from `git diff REF...HEAD`.")
    ap.add_argument("--list-only", action="store_true",
                    help="Print the selection and exit without running pytest.")
    ap.add_argument("--json", action="store_true", help="Machine-readable output.")
    ap.add_argument("--timeout", type=int, default=1800,
                    help="Hard bound in seconds (default 1800). A scoped run that "
                         "needs 30 min is not a fast tier — investigate, do not raise.")
    ap.add_argument("--triage", action="store_true",
                    help="On a FAIL, label every red: pre-existing (re-run alone, the "
                         "same failure without the change), owned (an open goal names "
                         "the test) and outside the change. The fast tier accepts a FAIL "
                         "only when every red carries all three. Costs minutes: a "
                         "worktree at the base commit, two runs of the reds in it, and "
                         "one read of the open goal queues.")
    args = ap.parse_args()

    if args.changed and args.since:
        print("[setup] --changed and --since are mutually exclusive", file=sys.stderr)
        return 3

    supplied = args.changed if args.changed else discover_changed(args.since)
    roots = _testpaths()
    idx = _index_tests(roots)
    if not idx:
        print("[setup] indexed 0 test files — check pytest.ini testpaths", file=sys.stderr)
        return 3

    # A source file is mapped to tests; an edited test file of the corpus runs itself.
    changed = [c for c in supplied if _is_source(c) or PROJECT_ROOT / c in idx]
    # What the filter removes is REPORTED (). A caller whose paths were all
    # removed saw only `changed_count: 0` and an INCONCLUSIVE reading "no changed
    # source file found", which says "you changed nothing" when the truth is "I
    # discarded everything you gave me". Same shape as the silent-signal class this
    # goal audits: the runner reports what it RAN and never what it declined to look
    # at (guard-1760). Order-preserving, and a duplicate in `supplied` is
    # deliberately kept in both lists rather than de-duplicated, so the two counts
    # always reconcile against the input.
    _kept = set(changed)
    dropped = [c for c in supplied if c not in _kept]

    per_file, unmapped = select(changed, idx)
    selected: set[Path] = set()
    for hits in per_file.values():
        selected |= hits

    # Tree scanners (): a change to a source or test file under one of the
    # scanner roots pulls in the whole-tree scanner set, because those tests read
    # the entire tree and no name reference reaches them. They are ADDED to the
    # selection (not merged into per_file), so the count below is what the change
    # itself covered and the scanner count is reported separately.
    scanners = _find_tree_scanners(idx)
    scanner_root_hit = any(c.startswith(TREE_SCANNER_ROOTS) for c in changed)
    if scanner_root_hit:
        selected |= scanners

    # A deleted source is checked for referrers, not tested (). The tests
    # that name it were selected above and still run.
    deleted = [c for c in changed if _is_deleted(c)]
    referrers, scanned = find_referrers(PROJECT_ROOT, deleted) if deleted else ({}, 0)
    if scanned:
        unmapped = [u for u in unmapped if u not in deleted]
    else:
        unmapped += [d for d in deleted if d not in unmapped]

    result = {
        "verdict": None,
        "changed_files": changed,
        "changed_count": len(changed),
        "dropped_inputs": dropped,
        "dropped_count": len(dropped),
        "unmapped_files": unmapped,
        "deleted_files": deleted,
        "deleted_referrers": referrers,
        "referrer_scan_files": scanned,
        "selected_count": len(selected),
        "corpus_count": len(idx),          # population control beside every count
        "selected_share_pct": round(100.0 * len(selected) / len(idx), 2) if idx else 0.0,
        # Tree scanners the change's selection ADDED (). 0 when no
        # changed file sits under a scanner root. The verdict prints this count so
        # a PASS says what it covered.
        "tree_scanner_count": len(scanners) if scanner_root_hit else 0,
        "tree_scanners": sorted(p.relative_to(PROJECT_ROOT).as_posix() for p in scanners),
        # Forward slashes on every OS (as_posix() is str() off Windows): the consumers compare these
        # paths with git's, and a Windows str() made every comparison miss (, ).
        "selected": sorted(p.relative_to(PROJECT_ROOT).as_posix() for p in selected),
        # pytest collects 0 tests from these (main()-style), so a green run says
        # nothing about them (, guard-1653).
        "zero_test_files": _zero_test_files(selected),
        "testpaths": [r.relative_to(PROJECT_ROOT).as_posix() for r in roots],
        "log": None,
        "elapsed_s": None,
        "reason": None,
    }

    # ── The tri-state gate, BEFORE any run ────────────────────────────────────
    if not changed:
        result["verdict"] = "INCONCLUSIVE"
        if dropped:
            result["reason"] = (
                f"every one of the {len(dropped)} {'supplied' if args.changed else 'changed'} path(s) was DROPPED before "
                "selection — nothing was verified. This is not 'you changed nothing'. "
                f"Dropped: {', '.join(dropped)}. A path is dropped unless it sits under "
                f"{HOOK_PREFIX}, or starts with one of {SOURCE_PREFIXES}, ends with one of "
                f"{SOURCE_SUFFIXES}, and contains no '/tests/' segment, or is a {TEST_GLOB} "
                "file under pytest.ini's testpaths, which runs itself. For any other file in a "
                "tests folder, pass the test file that uses it.")
        else:
            result["reason"] = ("no changed source or test file found — nothing was verified. "
                                "Pass --changed explicitly, or --since <ref>.")
        _emit(result, args.json)
        return 2
    if not selected:
        if deleted == changed and scanned:
            # Only deletions: the referrer check is their check, so no test is owed.
            if referrers:
                result["verdict"] = "INCONCLUSIVE"
                result["reason"] = f"every changed file is deleted, and {referrer_text(referrers)}"
                _emit(result, args.json)
                return 2
            result["verdict"] = "PASS"
            result["reason"] = ("every changed file is deleted and no remaining file names it (referrer "
                                f"check over {scanned} files): there is nothing to test")
            _emit(result, args.json)
            return 0
        result["verdict"] = "INCONCLUSIVE"
        result["reason"] = ("selection is EMPTY: no test in the corpus references any "
                            f"changed file ({', '.join(changed)}). This is a COVERAGE "
                            "finding, not a pass — the full suite would not cover them "
                            "either. Write a test, or close with the gap stated.")
        _emit(result, args.json)
        return 2

    if args.list_only:
        result["verdict"] = "LIST_ONLY"
        result["reason"] = "selection printed; pytest not run"
        _emit(result, args.json)
        return 0

    agent = os.environ.get("MIND_AGENT", "")
    log_path = _log_dir(agent) / f"scoped-{time.strftime('%Y%m%dT%H%M%S')}.log"
    t0 = time.time()
    rc, log_text = run_pytest(sorted(selected), log_path, args.timeout)
    result["elapsed_s"] = round(time.time() - t0, 1)
    result["log"] = str(log_path)

    tail = "\n".join(log_text.strip().splitlines()[-8:])
    if rc == 124:
        result["verdict"] = "INCONCLUSIVE"
        result["reason"] = f"timed out after {args.timeout}s — nothing was proven"
        _emit(result, args.json, tail)
        return 2
    if rc == 5:
        # pytest exit 5 = "no tests ran" — every selected file was skipped at
        # module level. Measured 2026-09-27 on the deciding box: a
        # selection consisting only of module-`importorskip`-gated files (12 of
        # them; the gated dependency absent on this box) exits 5 with a
        # green-looking "1 skipped" tail. The pre-fix code fell through to FAIL below — the wrong
        # direction: nothing FAILED, nothing RAN. INCONCLUSIVE, with the
        # module-skip evidence named ( outcome 3).
        mod_skip = _module_skip_files(selected, log_text)
        result["skipped_module_files"] = mod_skip
        result["verdict"] = "INCONCLUSIVE"
        if mod_skip:
            result["reason"] = (
                f"pytest ran 0 tests: {len(mod_skip)} selected file(s) were skipped "
                f"at MODULE level by `importorskip` (dependency absent on this box) — "
                f"{', '.join(mod_skip)}. Nothing ran, so nothing was verified; the "
                "skips are environmental, not red (g-115-10962 outcome 3).")
        else:
            result["reason"] = ("pytest ran 0 tests and no module-level importorskip "
                                "skip is visible in the run's own -rs summary — "
                                "nothing was verified (check the log for collection "
                                "errors).")
        _emit(result, args.json, tail)
        return 2
    if rc == 0:
        # Non-empty selection ran green. This is the ONLY path that returns PASS,
        # and `unmapped` still qualifies it; zero-test files are EXECUTED, not
        # just named ( outcome 2) — see the delegation below.
        zero = result["zero_test_files"]
        gaps = []
        if referrers:
            gaps.append(f"deleted files are still named: {referrer_text(referrers)}")
        if unmapped:
            gaps.append(f"these changed files are referenced by NO test: "
                        f"{', '.join(unmapped)}")
        if gaps:
            result["verdict"] = "PASS_WITH_GAPS"
            result["reason"] = ("selected tests passed, but " + "; and ".join(gaps)
                                + (". They were not verified by this run." if unmapped else "."))
            _emit(result, args.json, tail)
            return 2      # a gap is not a pass — INCONCLUSIVE for the gate's purposes
        if not zero:
            mod_skip = _module_skip_files(selected, log_text)
            if mod_skip:
                #  outcome 3: a green run is NOT a bare pass over
                # files whose tests were skipped at module level (importorskip,
                # dep absent on this box). The PASS is qualified and the files
                # are named, from the run's own -rs evidence only.
                result["skipped_module_files"] = mod_skip
                result["verdict"] = "PASS_WITH_SKIPS"
                result["reason"] = (
                    f"{len(selected)} test file(s) selected and green, but "
                    f"{len(mod_skip)} file(s) were SKIPPED at module level by "
                    f"importorskip (dependency absent on this box) and ran 0 "
                    f"tests: {', '.join(mod_skip)}. This PASS is QUALIFIED over "
                    "those files (g-115-10962 outcome 3).")
                _emit(result, args.json, tail)
                return 0
            result["verdict"] = "PASS"
            result["reason"] = f"{len(selected)} test file(s) selected and green"
            _emit(result, args.json, tail)
            return 0
        # pytest collected 0 tests from these — the ONLY runner that can execute
        # them is the invisible-suite runner, so the green pytest half is
        # extended with a delegation rather than left as a gap. The delegation
        # runs OUTSIDE the pytest log (own per-file tail, printed below).
        result["zero_test_delegated"] = True
        try:
            zrc, zout = run_invisible_delegation(zero, args.timeout)
        except subprocess.TimeoutExpired:
            result["verdict"] = "INCONCLUSIVE"
            result["reason"] = (f"selected tests passed, but the {len(zero)} zero-test "
                                f"file(s) ({', '.join(zero)}) timed out during invisible "
                                f"delegation after {args.timeout}s — they were not verified")
            _emit(result, args.json, tail)
            return 2
        result["zero_test_result"] = zout
        mod_skip = _module_skip_files(selected, log_text)
        if mod_skip:
            result["skipped_module_files"] = mod_skip
        if zrc == 0:
            if mod_skip:
                #  outcome 3: the delegated half is green, but some
                # pytest-collected files' tests never ran (module-level
                # importorskip, dep absent on this box) — qualified PASS.
                result["verdict"] = "PASS_WITH_SKIPS"
                result["reason"] = (f"{len(selected)} test file(s) selected: "
                                    f"{len(selected) - len(zero) - len(mod_skip)} pytest-collected and green, "
                                    f"{len(zero)} zero-test file(s) delegated to run-invisible-suites.sh and green, "
                                    f"but {len(mod_skip)} file(s) were SKIPPED at module level by importorskip "
                                    f"and ran 0 tests: {', '.join(mod_skip)}. This PASS is QUALIFIED over "
                                    "those files (g-115-10962 outcome 3).")
            else:
                result["verdict"] = "PASS"
                result["reason"] = (f"{len(selected)} test file(s) selected: {len(selected) - len(zero)} "
                                    f"pytest-collected and green, {len(zero)} zero-test file(s) "
                                    f"delegated to run-invisible-suites.sh and green")
            _emit(result, args.json, tail + "\n" + zout)
            return 0
        if zrc == 2:
            result["verdict"] = "INCONCLUSIVE"
            result["reason"] = (f"selected tests passed, but invisible delegation REFUSED "
                                f"({len(zero)} zero-test file(s), runner exit 2) — "
                                f"{zout.splitlines()[-1] if zout else 'no output'}. "
                                "Set MIND_AGENT or check the file paths; 'did not run' "
                                "must not read as pass.")
            _emit(result, args.json, tail + "\n" + zout)
            return 2
        result["verdict"] = "FAIL"
        result["reason"] = (f"pytest half passed, but invisible delegation FAILED "
                            f"({len(zero)} zero-test file(s), runner exit 1) — a "
                            "main()-style file in the selection is red")
        if args.triage:
            result["triage"] = {
                "qualifies": False, "reds": [], "base": None, "elapsed_s": 0.0,
                "problem": "the red is a main()-style file, which has no pytest test to label",
                "reason": "the red is a main()-style file, which has no pytest test to label"}
        _emit(result, args.json, tail + "\n" + zout)
        return 1
    hit = next((m for m in CONTENTION_MARKERS if m in log_text), None)
    if hit:
        # Void, not FAIL: every red may be environment, so triaging them would
        # chase ghosts. run-full-suite.py reads the same evidence as INVALID
        # (contended).
        result["verdict"] = "INCONCLUSIVE"
        result["reason"] = (f"pytest exited {rc} and its log names {hit!r}: the OS refused "
                            "to start a process (STATUS_DLL_INIT_FAILED), so the box ran "
                            "out of resources and this run proves nothing either way. "
                            "Re-run when the box is quieter (guard-1448, guard-7847).")
        _emit(result, args.json, tail)
        return 2
    result["verdict"] = "FAIL"
    result["reason"] = f"pytest exited {rc}"
    announced = False
    if args.triage:
        if not args.json:
            # The triage is minutes (two pytest arms, a worktree add, the queue reads): say
            # FAIL now, so a caller that stops waiting still has the verdict ().
            print(_verdict_line(result), flush=True)
            announced = True
        result["triage"] = _triage_fail(log_text, log_path, changed + dropped,
                                        args.since, agent, args.timeout)
        zero = result["zero_test_files"]
        if zero and result["triage"].get("qualifies"):
            # A FAIL that qualifies owes what a PASS runs: pytest collects 0 tests
            # from a main()-style file, so the pytest half never touched it
            # (). Only a qualifying FAIL pays; any other is already
            # sent to the full tier.
            tri = result["triage"]
            result["zero_test_delegated"] = True
            try:
                zrc, zout = run_invisible_delegation(zero, args.timeout)
            except subprocess.TimeoutExpired:
                zrc, zout = None, ""
            result["zero_test_result"] = zout
            files = f"{len(zero)} main()-style file(s) in the selection ({', '.join(zero)})"
            if zrc == 0:
                tri["reason"] += f"; {files} passed run-invisible-suites.sh"
            else:
                tri["qualifies"] = False
                if zrc is None:
                    how = f"timed out in run-invisible-suites.sh after {args.timeout}s and were not run"
                elif zrc == 1:
                    how = "FAILED run-invisible-suites.sh"
                else:
                    how = f"were NOT RUN: run-invisible-suites.sh exited {zrc}"
                tri["reason"] = f"{files} {how}"
            if zout:
                tail += "\n" + zout
    else:
        result["reason"] += (" — re-run with --triage to label each red: pre-existing, "
                             "owned, outside the change (run-full-suite-after-deep-code.md, "
                             "criterion (a))")
    _emit(result, args.json, tail, verdict_printed=announced)
    return 1


def _triage_fail(log_text: str, log_path: Path, listed: list[str], since,
                 agent: str, timeout: int) -> dict:
    """--triage on a pytest FAIL (). Deferred imports, as in
    run_invisible_delegation: only this path needs them. The base copy is
    pointed at this tree's world and meta: through the agent's conf, or on a
    .mind-data box through the paths _paths resolves here (guard-5253)."""
    from _scoped_triage import triage
    import _paths
    conf = _paths.agent_dir(agent) / "local-paths.conf" if agent else None
    mind_data = None
    if _paths.MIND_DATA_DIR.is_dir() and _paths.WORLD_DIR and _paths.META_DIR:
        mind_data = {"WORLD_PATH": str(_paths.WORLD_DIR), "META_PATH": str(_paths.META_DIR)}
    return triage(PROJECT_ROOT, log_text, log_path.with_suffix(".xml"), listed, since,
                  _variants, log_path.parent, timeout, conf=conf, mind_data=mind_data)


_TOP_LEVEL_TEST = re.compile(
    r"^(?:async\s+)?def test_|^class Test|^class \w+\([^)]*TestCase", re.MULTILINE)


def _zero_test_files(paths) -> list:
    """Selected files pytest collects nothing from: no top-level `def test_`,
    no `class Test*`, and no unittest.TestCase subclass (collected whatever its
    name). Checked 2026-09-25 against `pytest --collect-only` over all 1573
    test files: 0 false positives. It does not flag module-level
    `importorskip` files; pytest reports those as skipped rather than hiding
    them (g-115-10962 outcome 3: `_module_skip_files` names them instead)."""
    zero = []
    for p in paths:
        try:
            text = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not _TOP_LEVEL_TEST.search(text):
            try:
                zero.append(Path(p).relative_to(PROJECT_ROOT).as_posix())
            except ValueError:
                zero.append(str(p))
    return sorted(zero)


# The -rs skip-summary line for a module-level importorskip (measured
# 2026-09-27, the deciding box; <dep> = the gated dependency):
#   SKIPPED [1] core/scripts/tests/test_<module>.py:29: could not import '<dep>': No module named '<dep>'
# A TEST-LEVEL skip (`pytest.skip` / `skipif`) does NOT name an import — the
# 'could not import' clause is the module-skip discriminator, so a conditional
# skip in one test never qualifies a PASS that otherwise ran green.
_MODULE_SKIP_RE = re.compile(
    r"^SKIPPED \[\d+\] (\S+?)(?::\d+)?: could not import '([^']+)'")


def _module_skip_files(selected, log_text: str) -> list:
    """Selected files whose tests were skipped at MODULE level by
    `importorskip` (dependency absent on this box), from the run's OWN -rs
    evidence — not from re-reading source text, which would miss the box
    dimension (the same file runs normally where the dep exists).
    Returns sorted repo-relative names; an empty result means 'the green run
    ran everything it collected'."""
    hits: set[str] = set()
    selected_names = {p.name for p in selected}
    for line in log_text.splitlines():
        m = _MODULE_SKIP_RE.match(line.strip())
        if not m:
            continue
        raw = m.group(1)
        # -rs paths are rootdir-relative, and this runner's rootdir is always
        # PROJECT_ROOT (pytest.ini lives at the root): in-repo files appear
        # repo-relative, out-of-repo files (tmp_path probes) as ../ hops.
        # Resolve against PROJECT_ROOT, never CWD — the CWD is not a fact the
        # runner controls.
        cand = Path(raw)
        resolved = cand if cand.is_absolute() else PROJECT_ROOT / cand
        try:
            hits.add(resolved.resolve().relative_to(PROJECT_ROOT).as_posix())
        except (ValueError, OSError):
            if cand.name in selected_names:
                hits.add(cand.name)
    return sorted(hits)


def _verdict_line(result: dict) -> str:
    return f"VERDICT: {result['verdict']} — {result['reason']}"


def _emit(result: dict, as_json: bool, tail: str = "", verdict_printed: bool = False) -> None:
    if as_json:
        print(json.dumps(result, indent=2))
        return
    if not verdict_printed:
        print(_verdict_line(result))
    print(f"  changed: {result['changed_count']} file(s)  "
          f"selected: {result['selected_count']} of {result['corpus_count']} "
          f"({result['selected_share_pct']}% of corpus)")
    if result.get("tree_scanner_count"):
        print(f"  TREE-SCANNER SET: +{result['tree_scanner_count']} whole-tree scanner "
              f"file(s) added to the selection (g-306-811): "
              f"{', '.join(result.get('tree_scanners', []))}")
    if result.get("dropped_inputs"):
        print(f"  DROPPED before selection (not verified, not unmapped): "
              f"{', '.join(result['dropped_inputs'])}")
    if result["unmapped_files"]:
        print(f"  UNMAPPED (no test references these): {', '.join(result['unmapped_files'])}")
    if result.get("deleted_files"):
        named = result["deleted_referrers"]
        print(f"  DELETED, checked for referrers instead of tested ({result['referrer_scan_files']} files read): "
              f"{', '.join(result['deleted_files'])} -- "
              + (referrer_text(named) if named else "no remaining file names them"))
    if result.get("skipped_module_files"):
        print(f"  SKIPPED AT MODULE LEVEL (importorskip, dep absent on this box — "
              f"the PASS is qualified over these): "
              f"{', '.join(result['skipped_module_files'])}")
    if result["elapsed_s"] is not None:
        print(f"  elapsed: {result['elapsed_s']}s   log: {result['log']}")
    if result.get("triage"):
        from _scoped_triage import format_block
        for line in format_block(result["triage"]):
            print(line)
    if tail:
        print("  --- pytest tail ---")
        for line in tail.splitlines():
            print(f"  {line}")


if __name__ == "__main__":
    sys.exit(main())
