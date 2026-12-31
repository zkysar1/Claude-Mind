#!/usr/bin/env python3
"""domain-suite-gate.py — refuse a status=completed close while the world's
domain test suite is red or uncollectable, IF a domain script changed since
the goal was claimed (g-353-75).

WHY. The domain half of the test population lives at $WORLD_PATH/scripts —
external, gitignored, invisible to full-suite-recommender.sh (it detects
changes through git, so it reports "no code changes" for every domain-script
edit ever made — guard-1947). run-full-suite-after-deep-code.md names the
command for that half, but naming a command is honor-system, and a small-model
Body never runs it. Measured 2026-08-29 on a live deployment: two test modules
imported symbols that later units had removed from the modules they test; the
domain suite ended in `Interrupted: 2 errors during collection`, and every
later goal in that lane "verified" against a suite that could not collect.
guard-399: an instruction the LLM must follow at a step needs the gate that
makes skipping it impossible. This is that gate.

WHAT IT DOES, in order (each step is cheap until the last):
  1. No $WORLD_PATH/scripts, no runner hook AND no test_*.py under it → noop.
     A world without domain tests is a supported configuration, not a breakage
     (same stance as run-full-suite.sh's domain block).
  2. No code file under scripts/ (.py .sh .bash .yaml .yml .toml .cfg .ini)
     modified at or after the goal's claim → noop. The claim time is the
     earlier of `started` (stamped once, at the first claim, and kept across a
     release and re-claim) and `claimed_at` (the current claim's) on the goal
     record (read by id through aspirations-query.sh, else through
     aspirations-read.sh, never the store directly), so an
     edit made under an earlier claim still counts (g-115-14172). A RECURRING
     goal opens at its current claim instead, since its `started` is the first
     claim of its whole life (g-115-14290); a release logged since its last
     achievement keeps the wide window, bounded below by that achievement.
     `--since <iso>` overrides it; with neither readable the window falls back to the
     last 6 hours and says so (the agent queue never claims, so there that
     fallback is the normal path).
  2b. Of those files, keep only the ones THIS unit's sessions wrote (g-115-9084).
     The tree is shared and fleet-synced, so mtime alone answers "did anyone
     touch scripts/", not "did this goal": measured, about nine firings in ten
     (an upper bound) were another session's file, and each cost the 900 s
     bound for no verdict. The writer record is the per-agent edit log
     (uncommitted-edits.jsonl, rows stamped with the session id by the
     PostToolUse write hook); the changelog cannot attribute tool writes. The
     ids matched are the closing process's own plus the claim's plus the
     body_sid of every claim breadcrumb for the goal in the execution diary
     (g-115-14273: the claim record's two ids name only the LAST claimant, so a
     different session that re-claims and closes would read an earlier
     claimant's rows as a peer's); with --drain (a close by the completed-not-
     closed drain, g-375-146) the claim's and the diary's claimants, since that
     closer ran none of the unit. No row for any
     changed file → noop, naming the files it ignored. SKIP ONLY ON THAT
     POSITIVE EVIDENCE: no session id, no log, or a world outside the project
     root (where the hook records nothing) keeps the wide trigger and says why.
     A write made through Bash, or on another box, is not in the log and reads
     as someone else's: the one direction this can be wrong, said on the skip
     line so the reader can run the suite. A row made before the current claim
     is also dropped when the session's own claim record (the breadcrumbs
     aspirations-claim.sh leaves in the execution diary) puts it on another
     goal (g-115-14319); the log's own goal stamp is not that record. Why, and
     the measurements: core/config/rationale/domain-suite-gate-own-writes.md.
  3. Run the domain suite: the world-provided hook
     $WORLD_PATH/scripts/run-domain-tests.sh when present (Pattern B,
     domain-hooks.md — core names the slot, the world fills it), else
     `python3 -m pytest -q` with cwd=scripts so `from <pkg> import ...`
     resolves the way the rule's own command runs it. STORAGE_BACKEND=local is
     pinned (guard-955). Bounded at 1500 s (DEFAULT_TIMEOUT, g-115-9034: a full
     run took 990 s by hand on a loaded box; kept under the caller's own bound,
     see the constant). One stderr line goes out BEFORE it
     starts, naming the gate, the changed files and how long to expect: the
     bound, and the last run's length on this box, kept in the baseline file
     (g-375-02 — Bodies that were not told killed it and wrote status by hand).
  3a. SCOPED BY DEFAULT (a trial under g-115-16152, the default since g-378-17242): the run is the world test files that
     name a changed file (run-scoped-suite.py's rule: its file name, a .py or .sh variant of its stem, or an import of
     its module) plus every test that sweeps the live tree, handed to the runner hook as DOMAIN_TESTS_ONLY. A changed
     file no test names is said so on the run line and is not verified by name. The whole suite runs instead when
     DOMAIN_SUITE_SCOPED is set to anything but 1, the runner hook is missing, this box has no baseline yet, or a file
     that shapes every unit changed (conftest.py, pytest.ini, the runner hook). A whole run no longer fits the bound
     (the figures are at SCOPE_SWITCH below), so it ends in the fail-open WARN of step 4 and is no verdict.
  3b. Credential tripwire (g-353-79): the credential-NAMED files directly under
     the world, its parent and the project root (.env* / *token* / *secret* /
     *credential* / *.pem / *.key / *.p12 / id_*) are snapshotted by size+mtime
     around the run; if any was rewritten the close is BLOCKED whatever the
     suite's rc, and no override lifts it (a live deployment lost its token to
     a mocked-refresh test on 2026-08-29).
  4. rc 0 → pass. rc 5 (pytest: nothing collected) → pass, noted. A timeout
     or a pytest internal/usage error (3/4) is a gate fault → fail-open with a
     warning, and the warning says what the part that ran established
     (partial_verdict, g-115-10404): units finished, passed, failed and not
     certified, the unit it stopped in, and which finished reds are not in the
     baseline. rc 2 (collection error) → BLOCK, always. rc 1 (red) → the
     RATCHET: the failing set from the previous run on this box
     (world/domain-suite-baseline.json) is the baseline; the first run seeds
     it and passes; later runs block only on a red NOT in it, and a run whose
     reds are a subset passes and shrinks the baseline. A block exits 1 with
     the touched files and the last lines on stderr. `--override "<why>"`
     turns a block into a pass and appends one row to
     world/domain-suite-overrides.jsonl — the ledger is the audit, and a
     collection error is never a legitimate override (the message says so).
  4b. Before the ratchet, a failed unit whose WHOLE output is its interpreter
     failing to open the unit's own file is a unit the pull sweep cleared after
     the runner planned it (g-115-13808). When world/deletions.jsonl's newest row
     for its path is a delete it is VANISHED: named on a stderr line and in the
     verdict's `vanished` field, counted like a self-skip, not a red; with nothing
     else red the close passes. A file that is gone and NOT recorded stays a red,
     and the refusal says the file was gone. gone_units documents what "gone" is.
  4c. A plan this box keeps failing to finish is not started (g-353-13680). Each run that hits the bound is noted in a
     box-local file beside the retained logs (no-verdict.json), and a run that ends any other way clears the notes. When
     this box's two newest notes of this kind of plan (scoped or whole) each show a pace, units done by the bound scaled
     by the plans' sizes in test files, that puts THIS plan at 2 bounds or more, the close does not start a third run: it
     says what those runs established, in the fail-open WARN a timeout prints, and the close goes on. The first close 72 h
     after the newest note runs the suite as a probe. DOMAIN_SUITE_SKIP_UNFINISHABLE=0 runs it whatever the notes say.
     Why, and what this does not change: core/config/rationale/domain-suite-gate-own-writes.md.

Every branch is reported to _gate_log so the pass/block/override split is
measurable (gate-stats.sh --gate domain-suite-gate); the gate itself fails
OPEN on its own errors (decision `error`, exit 0) — a broken gate must never
wedge a close.

Usage:
    python3 core/scripts/domain-suite-gate.py --goal <id> --source <world|agent>
        [--since <iso>] [--override "<justification>"] [--timeout <s>] [--pre-suite-exit]

stdout: exactly one JSON line —
    {"gate": "domain-suite-gate", "decision": noop|pass|block|override|error,
     "reason": "...", "runner": "...", "touched": [...], "rc": N, "tail": [...]}
    An error from a run that began adds "partial": partial_verdict's fields.
exit:   0 on noop/pass/override/error; 1 on block.
        4 with --pre-suite-exit when the suite would run: it returns before the
        suite starts and prints and logs no verdict (g-115-13103).
"""

from __future__ import annotations

import argparse
import bisect
import ctypes
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _paths import PROJECT_ROOT, WORLD_DIR, agent_dir  # noqa: E402
from _gate_log import log as _gate_log  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  guard-580/581: never a bare "bash", never str(Path)

GATE_ID = "domain-suite-gate"  # MUST match the id in core/config/gates.yaml
RUNNER_HOOK = "run-domain-tests.sh"
# A SCOPED close run (): only the world test files that name a file this unit changed. The whole suite took
# 1,436 to 1,502 s and hit DEFAULT_TIMEOUT on 38 of 53 closes (2026-11-24..26), so most closes waited 25 min for no
# verdict. A per-box trial until  made it the default: the suite kept growing (zeta measured a whole run at
# 2,792 s on 2026-12-06 and 3,660 s on 2026-12-08, 223 to 235 units, and all 10 December gate logs on its box ended INCOMPLETE),
# so a whole run is now a fail-open WARN and no verdict. SCOPE_SWITCH set to anything but 1 runs the whole suite.
SCOPE_SWITCH = "DOMAIN_SUITE_SCOPED"
SCOPE_ENV = "DOMAIN_TESTS_ONLY"  # the runner hook runs only the test files it names
SCOPE_LINE = "domain-tests: SCOPED"  # the runner hook's word that it honoured SCOPE_ENV
SCOPE_TEST_GLOBS = ("test_*.py", "test-*.py", "test_*.sh", "test-*.sh")  # the runner hook's own globs
WHOLE_SUITE_FILES = {"conftest.py", "pytest.ini", RUNNER_HOOK}  # a change to one of these shapes every unit
# A test that reads the live tree (a lint over every script) names no changed file, so the naming rule never picks it,
# and a change to a file it reads reddens it unseen (guard-7862: the same blind spot in the core release tier). On
# 2026-11-26 4 world tests swept the live scripts or tests, and an anchored-scan rule missed one, so every scoped run
# also runs each python test that both scans a directory and anchors a path at its own file (43 of 402 that day).
# Over-inclusive on purpose: a wrong pick costs seconds; a missed sweep leaves the red for another box's whole run.
SWEEP_SCAN = re.compile(r"\.r?glob\(|\.iterdir\(|os\.listdir\(|os\.walk\(|glob\.glob\(|ls-files")
CODE_SUFFIXES = {".py", ".sh", ".bash", ".yaml", ".yml", ".toml", ".cfg", ".ini"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".locks", ".git", "node_modules", ".venv", "venv"}
FALLBACK_WINDOW = timedelta(hours=6)
# One minute of slack under the claim stamp: a Body that edits in the same
# minute it claims must not slip under the window on clock granularity.
SLACK_SECONDS = 60
# The per-agent log of every Write/Edit/MultiEdit a session made: one row per
# tool write (file relative to the project root, mtime in epoch seconds,
# edit_ts, goal_id, sid), written by uncommitted-edits-record.sh from the
# PostToolUse hook. It is the one record of WHICH SESSION wrote a world script,
# because the changelog does not see tool writes (; what it cannot
# see: core/config/rationale/domain-suite-gate-own-writes.md).
EDITS_LEDGER = "uncommitted-edits.jsonl"
# The per-agent execution diary beside it, and the line aspirations-claim.sh writes into it at every claim (goal_id,
# timestamp, body_sid): the one record of which goal a session was on when, which own_writes reads to tell a session's
# writes for other units from this one's (). The literal is shared with aspirations-claim.sh (writer) and
# stranded-claim-sweep.py CLAIM_BREADCRUMB_MARKER (reader); a test pins this copy against the writer.
EXEC_DIARY = "execution-diary.jsonl"
CLAIM_BREADCRUMB = b"claim-time liveness breadcrumb"
# Wall-clock budget for the WHOLE domain suite (). The suite outgrew the
# old 900 s: a full run took 990 s on a 20-core box at ordinary fleet load (140
# units, load average 7 to 8, 2026-10-22), about 1,019 s on a second box
# (2026-10-19) and 979 s on a third (2026-10-21), so the gate stopped mid
# shell-tail and failed open on 35 of the 46 suite-running firings of the week to
# 2026-10-22. A bound that is too short reads as false confidence (guard-5950); one
# that is too long is only a slower hang, so this errs long, up to the caller's own
# bound (next paragraph).
# ORDERING THIS MUST KEEP, IN BOTH DIRECTIONS (guard-1737, guard-7289). Inward: a
# shell unit's bound (300 s) < a pytest chunk's bound (900 s), both set in the
# world's runner, < this budget, so a hung unit or chunk is named by the runner
# before this clock fires. Outward: this budget plus the close's own work around
# the gate < the bound the CALLER puts on the close. That work is about 20 s when
# verify is its own call (measured with the gate a noop), but recurring-close.sh
# runs verify, state-update and learning-gate in one process: 156 s (),
# so the relation test allows 240 s. A backgrounded Bash call gets 30 min unless
# its timeout is set, and guard-7431 tells callers to background the close, so 1800 s here
# equalled it: the harness would kill the close before this clock fires, with no
# WARN and no verdict, after the verify had already mutated loop state
# (guard-7431). 1500 s leaves 300 s, covers the longest measured full run 1.47
# times over, and on a box whose run is longer still (a slow laptop box needed 20
# to 29 min, guard-7262) the gate fails open inside the caller's bound instead of
# being killed. The "Expect up to N min" line below derives from this value; the
# figure is also quoted by hand in worker-loop SKILL.md, aspirations-loop-digest.md,
# iteration-close-digest.md, domain-hooks.md and gates.yaml, which change with it.
DEFAULT_TIMEOUT = 1500
# --pre-suite-exit's code (): the suite would run. iteration-close runs the
# close's cheap refusing gates on it, then calls again without the flag.
PRE_SUITE_EXIT = 4
# How long a timed-out runner gets between SIGTERM and SIGKILL ().
# Enough for its EXIT trap to name the unit it was on; see run_suite.
TERM_GRACE_SECONDS = 5
# The isolated runtime dirs run_suite creates (). The prefix is how a LATER run
# recognises a leaked holder; the owner marker says whether the run that made the dir is alive.
RT_DIR_PREFIX = "domain-suite-rt-"
RT_OWNER_FILE = "gate.pid"
TAIL_LINES = 25
# Where a NON-CLEAN run's full output is preserved (). Gitignored,
# and already the home of this gate's own stderr, so a reader chasing a refusal
# looks in one place. See `_retain_log` for why `tail` alone was not enough.
# DOMAIN_SUITE_LOG_DIR redirects it — the gate's own tests must not write into
# the live tree, which is the "point the tests at a tmp path" pattern this
# script's refusal text already prescribes to others (guard-5541).
RETAINED_LOG_DIR = Path(os.environ.get("DOMAIN_SUITE_LOG_DIR")
                        or PROJECT_ROOT / "core" / "logs" / "domain-suite-gate")

# A plan this box keeps failing to finish (). A run that hits the bound is no verdict (the fail-open WARN in
# evaluate), so a box whose last runs each ended there with most of their units undone pays the whole bound at every
# close for the same no verdict. Each such run is noted in a box-local file beside the retained logs (core/logs is
# gitignored and never synced); a run that ends any other way clears the notes. When the two newest notes of this kind
# of plan show a pace that puts THIS plan at NO_VERDICT_FACTOR bounds or more, the close does not start a third, says
# what those runs established, and the first close NO_VERDICT_HORIZON after the newest note runs the suite as a probe.
# Why, and what this does not change: core/config/rationale/domain-suite-gate-own-writes.md, "A plan this box cannot finish".
NO_VERDICT_FILE = "no-verdict.json"
NO_VERDICT_KEEP = 4                      # newest notes kept
NO_VERDICT_STREAK = 2                    # the newest notes of the plan's kind that must ALL show the pace
NO_VERDICT_FACTOR = 2.0                  # bounds the plan must project to (a run that did 2 of 3 units projects 1.5)
NO_VERDICT_HORIZON = timedelta(hours=72)
SKIP_SWITCH = "DOMAIN_SUITE_SKIP_UNFINISHABLE"  # set to 0 to run the suite whatever the notes say

# ─── credential tripwire () ────────────────────────────────────────
# The suite this gate demands as the price of a close is also a process running
# with the Body's full environment. Measured 2026-08-29 23:46Z on a live
# deployment: the green re-run a close was waiting on persisted a MOCKED
# token-refresh response over the real token file (a save helper defaulting to a
# hardcoded absolute path), and the close then passed on that green. The gate
# cannot know a domain's credential paths, but it can know their SHAPE: a file
# directly under a governed root whose NAME says what it holds. Those are
# snapshotted (size, mtime) before the run and compared after; a rewrite is a
# BLOCK no override lifts — restoring the file and isolating the persistence
# path (guard-5541) is the only way through. Name only, not mode: measured on the
# deployment that motivated this, every bland-named 0600 file under the roots
# was a peer-written store or doc (forged-skills.yaml, program.md,
# requirements.txt) — under eight concurrent Bodies a mode heuristic blocks
# closes for writes no test made, and caught nothing a name does not. Stores
# and docs (.jsonl/.md) are skipped for the same reason even when named.
PRIVATE_NAME_RE = re.compile(r"(?i)^\.env|token|secret|credential|\.pem$|\.key$|\.p12$|^id_(rsa|ed25519|ecdsa)")
PRIVATE_SKIP_SUFFIXES = {".lock", ".pid", ".port", ".sock", ".log", ".tmp", ".bak", ".jsonl", ".md"}
# Ceiling on the content read behind the sha256 (). A credential file is
# small — the live .env.local that motivated this is ~2 KB — so anything past this
# is not one, and the gate declines to read it rather than pulling an arbitrarily
# large file into memory. Over the ceiling the digest is None, which classifies as
# `unverifiable` and warns, never as a silent "unchanged".
PRIVATE_HASH_MAX_BYTES = 1 << 20  # 1 MiB


def private_roots(world_dir: Path | None) -> list[Path]:
    """The world, its parent (where a deployment keeps .env.local beside .mind-data),
    and the project root — deduplicated, in that order."""
    roots: list[Path] = []
    candidates = ([Path(world_dir), Path(world_dir).parent] if world_dir else []) + [Path(PROJECT_ROOT)]
    for r in candidates:
        if r not in roots:
            roots.append(r)
    return roots


def _content_digest(p: Path, size: int) -> str | None:
    """sha256 of a credential-shaped file, or None when it cannot be established.

    The DIGEST, never the value: it is compared against another digest and never
    logged, emitted or carried into a message (guard-724 / guard-1563 — read a
    credential store by shape, never by content). A digest is not reversible and
    is not a value, which is what makes this the one content read the gate may do.

    None means "could not establish", and every caller must treat that as UNKNOWN
    rather than as 'unchanged' — an unreadable file is exactly the case where a
    confident answer would be wrong.
    """
    if size > PRIVATE_HASH_MAX_BYTES:
        return None          # not a credential file at that size; do not read it
    try:
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            h.update(fh.read(PRIVATE_HASH_MAX_BYTES + 1))
        return h.hexdigest()
    except OSError:
        return None


def private_files(roots: list[Path]) -> dict[str, tuple[int, int, str | None]]:
    """{path: (size, mtime_ns, sha256|None)} of the credential-shaped files DIRECTLY
    under each root.

    The digest was added by g-115-9346. Shape alone (size, mtime_ns) CANNOT tell a
    destructive clobber from a bare `touch` or a byte-identical round-trip rewrite,
    so a gate keying on it hard-refuses every close over an event that may have
    changed nothing — measured twice, contents byte-identical both times, with a
    refusal that states `--override-domain-suite does not apply`. The digest is what
    lets the two be separated; see classify_private_changes.
    """
    out: dict[str, tuple[int, int, str | None]] = {}
    for root in roots:
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for p in entries:
            try:
                st = p.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or p.suffix.lower() in PRIVATE_SKIP_SUFFIXES:
                continue
            if PRIVATE_NAME_RE.search(p.name):
                out[str(p)] = (st.st_size, st.st_mtime_ns, _content_digest(p, st.st_size))
    return out


def classify_private_changes(before: dict, after: dict) -> dict[str, list[str]]:
    """Split the credential-shaped files that moved across the suite window into
    what the instrument can actually support (g-115-9346).

    Returns {"content_changed": [...], "touched": [...], "unverifiable": [...]},
    each a sorted path list:

      content_changed — the file VANISHED, or its sha256 differs. The only class
                        that justifies a hard refusal: contents really are not what
                        they were.
      touched         — the (size, mtime_ns) signature moved but the sha256 is
                        IDENTICAL. Nothing was lost. A `touch`, a restore, or a
                        provisioner re-writing the same values all land here.
      unverifiable    — the signature moved and the digest could not be established
                        on one side or the other. NOT silently folded into either
                        class: the caller says so out loud.

    WHY THIS SPLIT EXISTS, stated so it is not "simplified" back: the predicate
    brackets a TIME WINDOW on a live multi-agent box, so it measures co-occurrence
    and never causation — any concurrent writer satisfies it exactly as a test
    would. Two independent investigations (one box, 86 tests; another box, 82 tests plus a
    full canonical runner pass under a 1-second watcher) found NO domain test that
    writes the live credential file, while the refusal it produced was hard and
    unoverridable. A guard that cannot be satisfied by any action available to the
    blocked agent is a wedge, not a guard — so only `content_changed` may block.
    """
    out = {"content_changed": [], "touched": [], "unverifiable": []}
    for path, sig in before.items():
        post = after.get(path)
        if post == sig:
            continue
        if post is None:
            out["content_changed"].append(path)     # vanished
            continue
        before_digest, after_digest = sig[2], post[2]
        if before_digest is None or after_digest is None:
            out["unverifiable"].append(path)
        elif before_digest != after_digest:
            out["content_changed"].append(path)
        else:
            out["touched"].append(path)
    return {k: sorted(v) for k, v in out.items()}


def rewritten_private_files(before: dict, after: dict) -> list[str]:
    """Paths whose signature changed, or that vanished, across the suite run.

    Retained as the raw any-movement predicate; the CLOSE decision now routes
    through classify_private_changes, which says WHICH KIND of movement it was.
    """
    return sorted(p for p, sig in before.items() if after.get(p) != sig)


# ─── discovery ────────────────────────────────────────────────────────────

def _scripts_dir(world_dir: Path | None) -> Path | None:
    if world_dir is None:
        return None
    d = Path(world_dir) / "scripts"
    return d if d.is_dir() else None


def _walk(scripts_dir: Path):
    """Yield files under scripts_dir, pruning the cache/venv dirs."""
    for root, dirs, files in os.walk(scripts_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            yield Path(root) / name


def has_domain_tests(scripts_dir: Path) -> bool:
    if (scripts_dir / RUNNER_HOOK).is_file():
        return True
    return any(p.name.startswith("test_") and p.suffix == ".py" for p in _walk(scripts_dir))


def touched_since(scripts_dir: Path, since: datetime) -> list[tuple[str, str]]:
    """[(relative path, mtime iso)] for code files modified at/after `since`."""
    cutoff = since.timestamp() - SLACK_SECONDS
    out = []
    for p in _walk(scripts_dir):
        if p.suffix not in CODE_SUFFIXES:
            continue
        try:
            mt = p.stat().st_mtime
        except OSError:
            continue
        if mt >= cutoff:
            out.append((p.relative_to(scripts_dir).as_posix(),
                        datetime.fromtimestamp(mt).strftime("%Y-%m-%dT%H:%M:%S")))
    out.sort(key=lambda t: t[1])
    return out


def _select_rule():
    """run-scoped-suite.py's select(): the one rule for which test files name a changed file ()."""
    spec = importlib.util.spec_from_file_location("_run_scoped_suite", SCRIPT_DIR / "run-scoped-suite.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.select


def scoped_selection(scripts_dir: Path, changed: list[str]) -> tuple[list[str], list[str], int]:
    """(test file names to run, changed files no test names, test files on disk).

    A changed test file selects itself. Any other changed file selects the test files that name it, by
    run-scoped-suite.py's rule: its file name, a .py or .sh variant of its stem, or an import of its module.
    Every test that sweeps the live tree (SWEEP_SCAN, anchored at its own file) runs too, whatever changed."""
    tests = scripts_dir / "tests"
    idx: dict[Path, str] = {}
    for pat in SCOPE_TEST_GLOBS:
        for t in sorted(tests.glob(pat)):
            try:
                idx[t] = t.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
    names = {t.name for t in idx}
    own = [c for c in changed if Path(c).parent.as_posix() == "tests" and Path(c).name in names]
    per_file, unmapped = _select_rule()([c for c in changed if c not in own], idx)
    sweeps = {t.name for t, text in idx.items() if t.suffix == ".py" and "__file__" in text and SWEEP_SCAN.search(text)}
    chosen = {Path(c).name for c in own} | {t.name for hits in per_file.values() for t in hits} | sweeps
    return sorted(chosen), unmapped, len(idx)


def scope_plan(scripts_dir: Path, world_dir: Path | None, touched: list[tuple[str, str]]):
    """(scoped, test file names, unmapped changed files, test files on disk, why the whole suite runs instead).

    Scoped unless SCOPE_SWITCH asks for the whole suite (set to anything but 1), and only while the world runner hook
    exists (it reads SCOPE_ENV), this box has a baseline to judge new reds against, and no changed file shapes every
    unit."""
    want = (os.environ.get(SCOPE_SWITCH) or "").strip()
    if want and want != "1":
        return False, [], [], 0, ""
    if not (scripts_dir / RUNNER_HOOK).is_file():
        return False, [], [], 0, "no world runner hook to scope"
    if load_baseline(world_dir) is None:
        return False, [], [], 0, "no baseline on this box yet, and a whole run seeds it"
    changed = [t[0] for t in touched]
    whole = [c for c in changed if Path(c).name in WHOLE_SUITE_FILES]
    if whole:
        return False, [], [], 0, f"{whole[0]} changed, and it shapes every unit"
    only, unmapped, total = scoped_selection(scripts_dir, changed)
    return True, only, unmapped, total, ""


# ─── claim time ───────────────────────────────────────────────────────────

def _parse_iso(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).strip()[:19])
    except ValueError:
        return None


def _goal_copies(goal_id: str, source: str) -> list[dict] | None:
    """Every record of this queue the per-goal query holds under the id, in the store's
    file order; None when the query cannot answer (an error, a timeout, a non-list)."""
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"),
            capture_output=True, text=True, timeout=60, check=False,
        )
        recs = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not isinstance(recs, list):
        return None
    return [r for r in recs if isinstance(r, dict) and r.get("id") == goal_id and r.get("source") in (None, source)]


def claim_record(goal_id: str, source: str) -> dict | None:
    """The goal's LIVE record through the daemon-routed readers (aspirations-query.sh,
    then aspirations-read.sh).

    The id picks the record, not the aspiration its prefix names (g-115-8424). A recurring
    goal is re-homed when its aspiration is archived, and what stays under the prefix is a
    `superseded` pointer or a stale twin (`started` from the goal's first life, no
    `claimed_at`, an old `lastAchievedAt`), or nothing. Read through the pointer the window
    opened weeks early, and through nothing it fell back to 6 h: neither opens at the goal's
    own claim. 9 of the 13 suite runs on one box (2026-11-07 to 11-20) closed a goal that
    was re-homed before the run. So the per-goal query comes first, and the first
    copy that is not superseded wins: the one the daemon's `_find_goal` hands every
    claim, update and release by id (g-353-65), as closure-evidence-gate.load_goal does.
    The prefix aspiration's read stays as the fallback when the query cannot answer or
    finds no live copy, so a box that cannot run the query behaves as before.

    Returns None when the record is unreadable — the caller falls back to a
    bounded window (FALLBACK_WINDOW, 6h) and says so; the gate never reads the
    store file directly. Both behaviours are this gate's founding contract,
    stated in the commit that built it (g-353-75, 109b9f2725: "noop without ...
    a code file newer than the goal's claimed_at (aspirations-read.sh;
    fallback 6h)"). The record carries `started` and `claimed_at` (the window
    opens at the earlier of the two; a recurring goal's, at its current claim,
    g-115-14290) and the session ids that held it (whose writes `own_writes`
    keeps).
    """
    parts = goal_id.split("-")
    if len(parts) < 3 or parts[0] != "g":
        return None
    live = [r for r in (_goal_copies(goal_id, source) or []) if r.get("status") != "superseded"]
    if live:
        return live[0]
    asp_id = "asp-" + parts[1]
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "aspirations-read.sh", "--source", source, "--id", asp_id),
            capture_output=True, text=True, timeout=60, check=False,
        )
        doc = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    for g in (doc.get("goals") or []) if isinstance(doc, dict) else []:
        if g.get("id") == goal_id:
            return g
    return None


# ─── whose write it was () ──────────────────────────────────────

def unit_sessions(rec: dict | None, *, drained: bool = False, goal_id: str | None = None,
                  diary: Path | None = None) -> set[str]:
    """The session ids that ran this unit: the closing process's own, plus the claim's, plus
    every earlier claimant's (g-115-14273).

    MIND_SID is the id bash-agent-inject exports to every command, and the gate
    runs inside the closing session, so it names the session that CLOSES. The
    claim's two ids (claimed_by_sid, executed_by_sid) add the session that
    started the unit when a restart handed it to another. A wider set only makes
    the gate run MORE often, which is the safe direction.

    A DRAINED close (g-375-146) is the exception: the completed-not-closed drain
    closes another session's finished unit, so the closing session ran none of
    it. Counting it charged the drainer's own recent domain writes to that
    unit's close and ran the suite for them; those writes are checked at the
    closes of the drainer's own units. The claim's ids alone name the unit's
    sessions then, and a record carrying neither still keeps the wide trigger.

    g-115-14273: the claim record's two ids name only the LAST claimant — the
    claim endpoint overwrites executed_by_sid at every claim — so when Body A
    edits under the goal, releases, and Body B re-claims and closes, Body A's sid
    is in neither set and its edit-log rows read as a peer's. The gate skips with
    "this unit's sessions wrote none of them" for a unit that did write. The
    claim record that DOES carry every claimant is the execution diary: every
    successful claim leaves a breadcrumb (CLAIM_BREADCRUMB) stamped with the
    claimant's body_sid and the goal id (aspirations-claim.sh; the same marker
    stranded-claim-sweep.py reads). With `goal_id` and `diary`, this set also
    takes the body_sid of every breadcrumb for that goal, so an earlier
    claimant's rows are visible. The per-session claim timeline in own_writes
    still decides WHICH of those rows count: a claimant's rows made under another
    goal are dropped there, so the over-attribution face (a long-lived session
    closing an unrelated goal, g-363-321 / g-393-07) is not widened here.
    """
    ids = set() if drained else {os.environ.get("MIND_SID", "")}
    if isinstance(rec, dict):
        ids.update(str(rec.get(k) or "") for k in ("claimed_by_sid", "executed_by_sid"))
    if goal_id and diary is not None:
        ids.update(_claimant_sids(goal_id, diary))
    return {i.strip() for i in ids if i.strip()}


def _claimant_sids(goal_id: str, diary: Path) -> set[str]:
    """The body_sid of every claim breadcrumb for `goal_id` in the execution diary.

    A breadcrumb that carries no usable body_sid (a reducer's, or a pre-
    g-378-18414 wrapper) contributes nothing; own_writes' timeline then keeps the
    wide trigger for that session, the safe direction. A diary that cannot be read
    contributes nothing, and own_writes' timeline keeps every row.
    """
    sids: set[str] = set()
    try:
        with open(diary, "rb") as fh:
            for raw in fh:
                if CLAIM_BREADCRUMB not in raw:
                    continue
                try:
                    crumb = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(crumb, dict) or crumb.get("goal_id") != goal_id:
                    continue
                who = crumb.get("body_sid")
                if isinstance(who, str) and who.strip():
                    sids.add(who.strip())
    except OSError:
        pass
    return sids


def edits_ledger(agent: str | None) -> Path | None:
    """This agent's edit log, or None when no agent is bound or its dir will not resolve."""
    if not agent:
        return None
    try:
        return agent_dir(agent) / "session" / EDITS_LEDGER
    except Exception:  # noqa: BLE001 — no resolvable agent dir means no log, i.e. the wide trigger
        return None


def _own_writes_outside_root(scripts_dir: Path, since: datetime, sids: set[str], ledger: Path,
                             cutoff: float, goal_id: str | None, claim_start: datetime | None,
                             diary: Path | None) -> tuple[set[str] | None, str]:
    """Attribution when the world sits OUTSIDE the project root ().

    The recorders log a world-script write as a row with an ABSOLUTE `file` and
    "world_script":true (both twins, byte-equal), so a row can be matched against
    scripts_dir directly. But a unit whose recorder PREDATES the change logs nothing
    there, and "no row" must not read as "wrote nothing" (rb-12529). The capability
    proof: the branch answers narrowed only when a row with "rec":2 — the version
    marker every new row carries — proves a session of THIS unit ran under a recorder
    that logs world scripts. Without that proof the wide trigger stands (None).

    Goal attribution (g-115-14319) works the same as in-root: a row made before the
    current claim is dropped only when the session's claim timeline puts it on another
    goal. Since the claim every row counts.
    """
    # Absolute path prefixes to match: the scripts_dir itself, resolved and raw.
    prefixes: list[str] = []
    for base in (scripts_dir, scripts_dir.resolve()):
        p = base.as_posix().rstrip("/") + "/"
        if p not in prefixes:
            prefixes.append(p)
    needles = [p.encode("utf-8") for p in prefixes]
    claim_cut = claim_start.timestamp() - SLACK_SECONDS if goal_id and claim_start else None
    # Build the claim timeline (same as in-root path).
    timeline: dict[str, tuple[list[float], list[str]]] = {}
    if claim_cut is not None and diary is not None:
        claims: dict[str, list[tuple[float, str]]] = {}
        try:
            with open(diary, "rb") as fh:
                for raw in fh:
                    if CLAIM_BREADCRUMB not in raw or not any(s.encode("utf-8") in raw for s in sids):
                        continue
                    try:
                        crumb = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(crumb, dict):
                        continue
                    who, claimed, when = crumb.get("body_sid"), crumb.get("goal_id"), _parse_iso(crumb.get("timestamp"))
                    if not isinstance(who, str) or who not in sids or not isinstance(claimed, str) or when is None:
                        continue
                    claims.setdefault(who, []).append((when.timestamp(), claimed))
        except OSError:
            claims = {}
        for sid, points in claims.items():
            points.sort()
            timeline[sid] = ([t for t, _ in points], [g for _, g in points])
    mine: set[str] = set()
    proven = False   # capability proof: a rec:2 row for any of this unit's sessions
    try:
        with open(ledger, "rb") as fh:
            for raw in fh:
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                sid, mt, f = row.get("sid"), row.get("mtime"), row.get("file")
                if not isinstance(sid, str) or sid not in sids or not isinstance(f, str):
                    continue
                if isinstance(mt, bool) or not isinstance(mt, (int, float)) or mt < cutoff:
                    continue
                # Capability proof: ANY rec:2 row for this unit's sessions proves the recorder is new —
                # it need not be a world-script row (a neutral framework-file edit proves the session ran
                # under the new recorder, so a world-script write would have been recorded too). Scanned
                # BEFORE the needles filter so a neutral row counts.
                if row.get("rec") == 2:
                    proven = True
                if row.get("world_script") is not True:
                    continue
                if not any(n in raw for n in needles):
                    continue
                if claim_cut is not None and mt < claim_cut and row.get("goal_id") != goal_id and sid in timeline:
                    times, goals = timeline[sid]
                    at = bisect.bisect_right(times, mt + SLACK_SECONDS) - 1
                    if at >= 0 and goals[at] != goal_id:
                        continue
                for p in prefixes:
                    if f.startswith(p):
                        mine.add(f[len(p):])
                        break
    except OSError as e:
        return None, f"the edit log is unreadable ({type(e).__name__})"
    if not proven:
        # No rec:2 row: the recorder that wrote this log predates the change (or the session wrote
        # nothing), so "no world-script row" cannot be read as "wrote none". Wide trigger.
        return None, "the world's scripts sit outside the project root and the edit log holds no " \
                     "rec:2 row proving this unit's sessions ran under a recorder that logs world scripts"
    return mine, ""


def own_writes(scripts_dir: Path, since: datetime, sids: set[str], ledger: Path | None,
               project_root: Path, *, goal_id: str | None = None,
               claim_start: datetime | None = None,
               diary: Path | None = None) -> tuple[set[str] | None, str]:
    """(files under scripts_dir that this unit's sessions wrote since `since`, "") — paths relative to scripts_dir.

    (None, why) when the edit log cannot speak for this tree; the caller then
    keeps the wide mtime trigger. Skipping the suite needs POSITIVE evidence
    that the changed files came from elsewhere, so every blind spot of the log
    that this function CAN see answers None:
      - no session id to match rows against;
      - no log, or an unreadable one;
      - a world that sits outside the project root: the recorder drops every
        path outside it, so an empty answer there would mean "nothing recorded",
        not "nothing written".
    What it cannot see, a write made through Bash instead of a Write/Edit tool
    and a write made on another box, reads as someone else's, so the answer is
    an UPPER bound on peer files (rb-12528, rb-12529).

    GOAL ATTRIBUTION (g-115-14319), when `goal_id` and `claim_start` are both given.
    One worker session runs many units, so a window opened before the current claim
    (a goal released and re-claimed, or released since its last achievement) holds
    that session's rows for OTHER units. The edit log's own `goal_id` cannot say
    which: until g-378-18813 (2026-12-15) the recorder stamped a worker's rows with
    the reducer's in-flight goal, rows written before a box ran that fix keep that
    stamp, and a change seen in a Bash command carries none.
    The session's CLAIM record can: every claim leaves a breadcrumb in `diary`
    (CLAIM_BREADCRUMB, with the claimant's body_sid), so the goal a session was on
    at time t is the goal of its latest claim at or before t. A row made before the
    current claim (less the slack) is dropped ONLY on that positive evidence, a
    session timeline that puts it on another goal. A row counts when the closing
    goal was the session's latest claim then (an earlier claim of the same goal, so
    g-115-14172 holds), when the row is stamped with the closing goal, when no
    breadcrumb of that session reaches back that far, and when the diary is
    missing or unreadable. Since the claim every row counts. Without `goal_id` and
    `claim_start` every row in the window counts, as before.
    Why, and the measurement: core/config/rationale/domain-suite-gate-own-writes.md.
    """
    if not sids:
        return None, "no session id for this close"
    if ledger is None or not ledger.is_file():
        return None, "this agent has no edit log"
    prefixes: list[str] = []
    for base, root in ((scripts_dir, project_root), (scripts_dir.resolve(), project_root.resolve())):
        try:
            p = base.relative_to(root).as_posix() + "/"
        except ValueError:
            continue
        if p not in prefixes:
            prefixes.append(p)
    cutoff = since.timestamp() - SLACK_SECONDS
    if not prefixes:
        # : the world sits OUTSIDE the project root, so the old code answered None here
        # ("records nothing") and kept the wide trigger. The recorders now log a world-script write as a
        # row with an ABSOLUTE `file` and "world_script":true (both twins, byte-equal), so attribution is
        # possible. But a unit whose recorder PREDATES the change logs nothing there, and "no row" must not
        # read as "wrote nothing" (rb-12529). The capability proof: the branch answers narrowed only when a
        # row with "rec":2 — the version marker every new row carries — proves a session of THIS unit ran
        # under a recorder that logs world scripts. Without that proof the wide trigger stands.
        return _own_writes_outside_root(scripts_dir, since, sids, ledger, cutoff, goal_id, claim_start, diary)
    claim_cut = claim_start.timestamp() - SLACK_SECONDS if goal_id and claim_start else None
    timeline: dict[str, tuple[list[float], list[str]]] = {}   # sid -> (claim times, goals), time-sorted
    if claim_cut is not None and diary is not None:
        claims: dict[str, list[tuple[float, str]]] = {}
        try:
            with open(diary, "rb") as fh:
                for raw in fh:
                    if CLAIM_BREADCRUMB not in raw or not any(s.encode("utf-8") in raw for s in sids):
                        continue
                    try:
                        crumb = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(crumb, dict):
                        continue
                    who, claimed, when = crumb.get("body_sid"), crumb.get("goal_id"), _parse_iso(crumb.get("timestamp"))
                    if not isinstance(who, str) or who not in sids or not isinstance(claimed, str) or when is None:
                        continue
                    claims.setdefault(who, []).append((when.timestamp(), claimed))
        except OSError:
            claims = {}   # no diary to read is a blind spot, not evidence: every row stays
        for sid, points in claims.items():
            points.sort()
            timeline[sid] = ([t for t, _ in points], [g for _, g in points])
    needles = [p.encode("utf-8") for p in prefixes]
    mine: set[str] = set()
    try:
        with open(ledger, "rb") as fh:
            for raw in fh:
                if not any(n in raw for n in needles):
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                sid, mt, f = row.get("sid"), row.get("mtime"), row.get("file")
                if not isinstance(sid, str) or sid not in sids or not isinstance(f, str):
                    continue
                if isinstance(mt, bool) or not isinstance(mt, (int, float)) or mt < cutoff:
                    continue
                if claim_cut is not None and mt < claim_cut and row.get("goal_id") != goal_id and sid in timeline:
                    times, goals = timeline[sid]
                    at = bisect.bisect_right(times, mt + SLACK_SECONDS) - 1
                    if at >= 0 and goals[at] != goal_id:
                        continue   # this session's own claim record had it on another goal then
                for p in prefixes:
                    if f.startswith(p):
                        mine.add(f[len(p):])
                        break
    except OSError as e:
        return None, f"the edit log is unreadable ({type(e).__name__})"
    return mine, ""


# ─── the run ──────────────────────────────────────────────────────────────

def runner_command(scripts_dir: Path) -> tuple[list[str], str]:
    hook = scripts_dir / RUNNER_HOOK
    if hook.is_file():
        return bash_cmd(hook), "scripts/" + RUNNER_HOOK
    return [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--color=no"], "python -m pytest (cwd=scripts)"


def _retain_log(log_path: str, goal_id: str) -> str | None:
    """Copy a NON-CLEAN run's log somewhere a human can read it later; None on failure.

    g-115-9560: this function is the whole of that goal's third outcome. The run
    log was written to a mktemp file, read once, and unlinked in the `finally`
    below — so on a red run the ONLY surviving evidence was `tail` (25 lines).
    The domain runner reports one line per unit, and the suite is ~97 units, so a
    failure at [17/97] and every assertion line under it fell outside that window
    and was destroyed. Measured 2026-09-09 on a fleet box: exactly one real red,
    `[17/93] FAIL test_deploy_hold_check_freshness.sh (rc=1)`, whose failure text
    no longer existed by the time anyone read the refusal. A red whose only
    evidence is auto-deleted is close to unfixable by anyone who was not watching
    it live — and this gate BLOCKS every close on the box while it stands, so the
    cost of not being able to diagnose it is paid by every agent here.

    Clean runs still delete: the point is to keep what a reader needs, not to
    accumulate a log per close. `core/logs/` is the established home for this
    class of file — this gate's own stderr already lands there, redirected by
    `iteration-close.sh` into `core/logs/iteration-close-stderr.log` — and
    the whole dir is gitignored (`.gitignore:199`, measured g-115-9560).

    NOTHING PRUNES THESE, DELIBERATELY (g-115-9560). Measured while adding this:
    no reaper covers `core/logs/` — `housekeeping-tick.py` Lane A drains
    `agents/<agent>/temp/`, not this tree. That is the intended state, because a
    retained log is written ONLY when the suite did not come back clean, and per
    the gate's own contract (g-353-75) that is the case that BLOCKS every close
    on the box until someone fixes it. So the population is bounded by how often
    a close is blocked, not by close volume. A reaper here would be a second
    thing that can delete the one copy of a failing run — the defect this
    function exists to remove. If the dir ever does grow enough to matter, that
    growth is itself the finding.
    """
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", goal_id or "unknown")
    dest = RETAINED_LOG_DIR / f"{safe}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
    try:
        RETAINED_LOG_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(log_path, dest)
        return str(dest)
    except OSError as e:  # fail-open: a gate must never wedge a close over a log
        print(f"domain-suite-gate: could not retain run log: {e}", file=sys.stderr)
        return None


def _proc_runtime_dir(pid: int) -> str | None:
    """RUNTIME_DIR from /proc/<pid>/environ: that ONE key, never the rest of the environment
    (guard-6847). None when unreadable or unset; a read that fails is not evidence either way."""
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    for item in raw.split(b"\0"):
        if item.startswith(b"RUNTIME_DIR="):
            return item[len(b"RUNTIME_DIR="):].decode("utf-8", "replace")
    return None


def _live_gate(pid: int) -> bool:
    """True when `pid` is a running domain-suite gate. The cmdline check is what keeps a recycled pid
    from reading as a live owner. /proc only: os.kill(pid, 0) is not a liveness probe on Windows (guard-668)."""
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return b"domain-suite-gate" in cmd


def _terminate(pids: list[int]) -> int:
    """SIGTERM, a short grace, then SIGKILL for whatever is left. Returns how many were signalled."""
    import signal
    sent = 0
    for sig in (signal.SIGTERM, signal.SIGKILL):
        live = []
        for pid in pids:
            try:
                os.kill(pid, sig)
                live.append(pid)
                sent += sig == signal.SIGTERM
            except OSError:
                continue
        if sig == signal.SIGTERM and live:
            time.sleep(min(TERM_GRACE_SECONDS, 2))
        pids = live
    return sent


def reap_runtime_holders(rt_dir: str, *, stale_only: bool = False) -> int:
    """Kill processes whose RUNTIME_DIR is `rt_dir`, or (stale_only) any earlier gate's dir ().

    A timed-out run kills only the runner, so the daemon its tests spawned under the private runtime
    dir is reparented to PID 1 and outlives the close (3 to 10 on one box in 2h). The dir is the one
    handle every such descendant shares. Linux /proc only: no /proc means nothing is scanned, which is
    the pre-existing behaviour, never an error. A stale dir is one whose owner marker names a gate that
    is not running; a dir that still exists with no marker is left alone, since it may be a peer's run.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return 0
    base = tempfile.gettempdir()
    me = os.getpid()
    victims = []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        pid = int(entry.name)
        env_dir = _proc_runtime_dir(pid)
        if not env_dir:
            continue
        if not stale_only:
            if env_dir == rt_dir:
                victims.append(pid)
            continue
        d = Path(env_dir)
        if d.name.startswith(RT_DIR_PREFIX) and str(d.parent) == base and env_dir != rt_dir:
            try:
                owner = int((d / RT_OWNER_FILE).read_text().strip())
            except FileNotFoundError:
                owner = None if d.exists() else 0
            except (OSError, ValueError):
                continue
            if owner == 0 or (owner is not None and not _live_gate(owner)):
                victims.append(pid)
    return _terminate(victims) if victims else 0


# ─── Windows: one kill-on-close Job Object holds the runner's whole tree () ─────────────
# reap_runtime_holders reads /proc, which Windows lacks, so there a timed-out or dying close left the
# real runner (usr/bin/bash.exe under the bin/ launcher stub) and everything it started running: one
# orphaned suite per close, still starting units hours after the gate gave up (measured 2026-10-29,
# 10-30 and 11-05 on the owner's desktop). taskkill /T is no remedy: MSYS2 descendants are not linked
# to their parent by PID, so its tree walk misses them (rb-12264, rb-101179). A Job Object holds every
# process made inside it whatever its parent links say, and with kill-on-close the OS ends them all
# when the last handle closes, which includes the gate process itself dying. No pid-liveness probe is
# involved, so guard-668 (os.kill(pid, 0) is not a probe on Windows) does not arise. The shape is the
# one measured on that desktop in world/scripts/billing_accuracy_guard.py (_kill_on_close_job, 2026-11-07:
# a 60 s sleep.exe descendant dead and the pipe released at the limit); core cannot import world code.
# The runner is created suspended and resumed only once it is in the job: a process it starts before it is
# assigned stays outside. Measured 2026-12-07 on this gate with a 2 s stall between launch and assignment:
# the real bash and both its sleeps outlived the run.
# Fixed-width field types, not wintypes: the layout then reads the same on every platform, which is
# what lets a test on Linux pin it (DWORD is wintypes' c_ulong, 8 bytes, there).
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_EXTENDED_LIMIT_CLASS = 9  # JobObjectExtendedLimitInformation
_PROCESS_SET_QUOTA_AND_TERMINATE = 0x0101  # what AssignProcessToJobObject needs on the process handle
_CREATE_SUSPENDED = 0x00000004  # the runner starts frozen, so it is in the job before it can start anything


class _JobBasic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32)]


class _JobIo(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JobExtended(ctypes.Structure):
    _fields_ = [("Basic", _JobBasic), ("Io", _JobIo), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _is_windows() -> bool:
    """One seam for the platform branch, so a test on Linux can take the Windows path (rb-12761)."""
    return os.name == "nt"


def _kernel32():
    """kernel32 with the job-object prototypes set. Windows only: ctypes.WinDLL does not exist elsewhere."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = ctypes.c_void_p
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    return k32


def _ntdll():
    """ntdll with NtResumeProcess typed. Windows only, like _kernel32()."""
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
    ntdll.NtResumeProcess.restype = ctypes.c_long
    return ntdll


def _resume_process(proc) -> None:
    """Windows only. Let a runner created with _CREATE_SUSPENDED run (NtResumeProcess, the call psutil's
    resume() makes). Raises on failure, so run_suite kills the frozen runner and the gate fails open."""
    status = _ntdll().NtResumeProcess(int(proc._handle))
    if status != 0:
        raise OSError("NtResumeProcess failed (status 0x%08x)" % (status & 0xFFFFFFFF))


def _kill_on_close_job(proc):
    """Windows only. Put `proc` in a Job Object with kill-on-close and return an idempotent close() that ends
    everything in the job, or None when the job could not be made: the run then behaves as it did before this
    goal (the runner is reaped, its descendants are not) and says why on stderr. Never raises: a gate must not
    wedge a close over its own safety net."""
    try:
        k32 = _kernel32()
        job = k32.CreateJobObjectW(None, None)
        if not job:
            raise OSError("CreateJobObjectW returned no handle (winerror %s)" % getattr(ctypes, "get_last_error", lambda: 0)())
        info = _JobExtended()
        info.Basic.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        handle = k32.OpenProcess(_PROCESS_SET_QUOTA_AND_TERMINATE, False, proc.pid)
        ok = (bool(handle)
              and bool(k32.SetInformationJobObject(job, _JOB_EXTENDED_LIMIT_CLASS, ctypes.byref(info), ctypes.sizeof(info)))
              and bool(k32.AssignProcessToJobObject(job, handle)))
        winerror = getattr(ctypes, "get_last_error", lambda: 0)()
        if handle:
            k32.CloseHandle(handle)
        if not ok:
            k32.CloseHandle(job)
            raise OSError("the runner could not be put in the job (winerror %s)" % winerror)
    except Exception as exc:  # noqa: BLE001 - fail open, and say why: the next reader needs the reason
        print("domain-suite-gate: no kill-on-close job (%s: %s); a timed-out suite's descendants will outlive it"
              % (type(exc).__name__, exc), file=sys.stderr)
        return None
    closed: list[bool] = []

    def close() -> None:
        if not closed:  # a handle value can be reused once closed, so never close it twice
            closed.append(True)
            k32.CloseHandle(job)

    return close


def run_suite(scripts_dir: Path, timeout: int, goal_id: str,
              only: list[str] | None = None) -> tuple[int | None, list[str], set[str], str | None, list[str]]:
    """(rc, last lines, failing ids, retained log path, every non-blank line).
    rc None = exceeded `timeout`.

    The fourth element is the path a NON-CLEAN run's full output was preserved at,
    or None (clean run, or the copy failed). See `_retain_log`. The fifth is the
    whole run, for the readers below that need a unit's header AND its own lines.
    """
    cmd, _ = runner_command(scripts_dir)
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"  # guard-955: any test runner, always
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTEST_ADDOPTS", None)
    if only:
        env[SCOPE_ENV] = " ".join(only)  # : the runner hook runs only these test files
    else:
        env.pop(SCOPE_ENV, None)  # a selection inherited from the caller never narrows a whole run
    # : isolate the suite's DAEMON RUNTIME. RUNTIME_DIR is the B16
    # override (`RT_DIR="${RUNTIME_DIR:-$PROJECT_ROOT/mind_api/state}"` in
    # mind-api-start.sh, and lifecycle.runtime_dir). Without it, a suite child
    # that reaches ANY daemon-backed wrapper hits rt_ensure_running -> rt_spawn,
    # claims the SHARED mind_api/state/daemon.port, and force-kills the live
    # daemon. MEASURED 2026-09-05/06 on desktop-host: NINETEEN daemon starts
    # in 57 minutes, each on a new port and a new parent_pid, wedging every
    # in-flight wrapper with "daemon is unreachable" — one close printed its
    # probe URL literally as `127.0.0.1:?` because daemon.port was EMPTY
    # mid-rewrite when the wrapper read it.
    #
    # The existing  chokepoint does NOT cover this path. It refuses a
    # shared-runtime claim only from a process that pytest started (under_pytest, asked by
    # _runtime.sh and mind-api-start.sh), and the domain runner is a BASH aggregator —
    # runner_command() returns bash_cmd(hook) for the world's run-domain-tests.sh
    # — so nothing that runner starts itself is refused.
    # Isolation also contains guard-1144: the STORAGE_BACKEND=local pin above is
    # INHERITED by any daemon the suite respawns, so a shared-port respawn hands
    # the live fleet a LocalBackend split-brain on top of the port churn.
    #
    # This bounds the BLAST RADIUS of an orphan, not its existence: a suite that
    # outlives its parent still runs (see the guard-4375 note below), but it can
    # no longer touch the shared daemon. Reaping the child is the goal's separate
    # outcome and is not attempted here.
    # BOTH names are required, and setting only one silently covers half the
    # surface. There are TWO spawn paths with TWO different variable names:
    #   _runtime.sh:33      RT_DIR="${RT_DIR:-$PROJECT_ROOT/mind_api/state}"
    #   mind-api-start.sh:52 RT_DIR="${RUNTIME_DIR:-$PROJECT_ROOT/mind_api/state}"
    # A wrapper reaches EITHER (rt_ensure_running -> rt_spawn, or the launcher
    # directly), and _runtime.sh never reads RUNTIME_DIR at all — grep it: the
    # only occurrences are comments. Its own note at :397 states the split
    # ("via RT_DIR here ... or RUNTIME_DIR in mind-api-start.sh") and records
    # that fixtures "set RT_DIR and never RUNTIME_DIR". So RUNTIME_DIR alone
    # isolates the launcher path and leaves rt_spawn claiming the shared dir —
    # which is the MORE common path, since it is what an ordinary daemon-backed
    # wrapper call takes. Setting both is what actually closes it.
    rt_dir = tempfile.mkdtemp(prefix=RT_DIR_PREFIX)
    (Path(rt_dir) / RT_OWNER_FILE).write_text(str(os.getpid()))
    reap_runtime_holders(rt_dir, stale_only=True)  # : retire an earlier run's leaked holders
    env["RUNTIME_DIR"] = rt_dir
    env["RT_DIR"] = rt_dir
    # : the isolation above leaves a unit that reaches a daemon-backed
    # wrapper with NO daemon, and since b599f12f86 (, 2026-09-21) it cannot
    # get one: an empty runtime dir may not spawn while ANY live daemon exists
    # (daemon.log `start-refused`, reason `unreferenced-daemon-alive`). The wrapper
    # still retries and then waits out the readiness window, so each such call burned
    # ~15.5 s and failed anyway. Measured on a fleet box: 17 calls in one unit = 277 s, with
    # that unit's own timeout at 300 s and the gate's budget at 900 s. RT_NO_AUTOSPAWN
    # (the flag _runtime.sh keeps for "daemon-down test suite, CI gates") makes the
    # same call fail in ~0.02 s with the same rc and the same "daemon is unreachable"
    # block, so a unit's own daemon-absent self-skip () still matches. The
    # isolation itself is untouched; this only stops paying for a spawn that cannot
    # succeed (guard-7037: never speed the gate up by deleting the isolation). Set
    # unconditionally because the gate runs from a close, which itself needs the live
    # daemon, so the refusal is the case in every close. A hand run on a box with no
    # live daemon gets fast failures here where it used to get a private spawned one.
    env["RT_NO_AUTOSPAWN"] = "1"
    # guard-4375: `timeout` is DECORATIVE against a Git-Bash child whenever
    # stdout or stderr is a PIPE. The kill fires on schedule; what blocks is the
    # post-kill communicate() reap inside subprocess.run — it takes no timeout,
    # and a surviving descendant of the runner still holds the inherited pipe
    # write handle, so the reader threads never see EOF. MEASURED on this box
    # 2026-09-05: `--goal ` ran 51 min against timeout=900 while the
    # runner kept spawning children, wedging three Bodies' closes. capture_output
    # is not an option here because the verdict READS the output (guard-4375:
    # "parameterize the helper" rather than DEVNULL when the caller reads it), so
    # redirect to a file — the idiom run-full-suite.py and framework_pull.py
    # already use — and read it back. Positive control, same box: pipes hung
    # >37s at timeout=3 with no exception; the file redirect raised at 3.1s.
    fd, log_path = tempfile.mkstemp(prefix="domain-suite-gate-", suffix=".log")
    os.close(fd)
    rc: int | None = None
    timed_out = False
    retained: str | None = None
    close_job = None  # Windows: ends the runner's whole tree ()
    try:
        with open(log_path, "w", encoding="utf-8", errors="replace") as fh:
            # stdin is /dev/null (). The suite has no use for the close's own stdin, and a Body's
            # is a pipe that need not reach EOF: a unit that read it would wait out its per-unit bound
            # instead of failing at once (the class  fixed in loop-state-save.sh, guard-5140).
            # Defensive only: the 2026-09-20 stall that suggested it was not reproduced, and its premise
            # (a hang at zero CPU) was withdrawn on the goal.
            with subprocess.Popen(cmd, cwd=str(scripts_dir), env=env, stdin=subprocess.DEVNULL,
                                  stdout=fh, stderr=subprocess.STDOUT,
                                  creationflags=_CREATE_SUSPENDED if _is_windows() else 0) as proc:
                try:
                    if _is_windows():
                        # : job the frozen runner first, then let it run, whether or not the job was made.
                        close_job = _kill_on_close_job(proc)
                        _resume_process(proc)
                    rc = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    # SIGTERM FIRST, SIGKILL only after a grace ().
                    # subprocess.run's timeout path SIGKILLs the runner, and
                    # SIGKILL cannot be trapped, so the runner's EXIT trap never
                    # ran here. That trap writes the ONLY line that names the unit
                    # the run was on ("last unit started: ..."), and 0 of 59
                    # retained logs on one box carried it. Measured on a bash
                    # runner blocked in a command substitution: it exits 1ms after
                    # SIGTERM with the line written. On Windows terminate() is
                    # kill(), so nothing changes there. This reaps the runner only; its descendants
                    # go with the Job Object closed in the finally block on Windows, and with
                    # reap_runtime_holders elsewhere ().
                    proc.terminate()
                    try:
                        proc.wait(timeout=TERM_GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                except BaseException:
                    proc.kill()  # what subprocess.run does on an interrupt
                    raise
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    finally:
        #  (Windows): end the runner's whole tree FIRST, so the log is final before it is retained
        # and no descendant still holds it open for the unlink below.
        if close_job:
            close_job()
        # PRESERVE BEFORE DELETING, and only when the run was not clean
        # (). The ordering is the whole point: the old code read the
        # text into memory and unlinked, so the file every later reader wanted
        # was gone before the verdict was even computed.
        if timed_out or rc not in (0, 5):
            retained = _retain_log(log_path, goal_id)
        # A timed-out runner's descendants may still hold the file open; on
        # Windows that makes the unlink fail. Leaking one temp file beats
        # raising over cleanup.
        try:
            os.unlink(log_path)
        except OSError:
            pass
        # Same reasoning for the isolated runtime dir, and more so: an orphaned
        # suite's daemon holds daemon.pid/port open under it, so on Windows the
        # tree is often UNREMOVABLE here. ignore_errors keeps cleanup from
        # raising over a leaked tmp dir — the isolation has already done its job
        # by the time we get here, and a stale tmp dir harms nobody.
        reap_runtime_holders(rt_dir)  # : the daemon a test spawned under rt_dir
        shutil.rmtree(rt_dir, ignore_errors=True)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if timed_out:
        return None, lines[-TAIL_LINES:], set(), retained, lines
    return rc, lines[-TAIL_LINES:], failing_ids(lines), retained, lines


_PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)")
# The runner's per-unit verdict: `[N/M] FAIL test_x.sh (rc=1)`, `[6/77] FAIL pytest batch (rc=1)`.
_RUNNER_UNIT_FAIL = re.compile(r"^\s*\[\d+/\d+\]\s+FAIL\s+(.+?)(?:\s+\(rc=\d+\))?\s*$")
# A bare `FAIL <unit>` only when <unit> looks like a file or a node id. A shell test's
# INNER assertion lines (`  FAIL the tag alone decides whether it retries`) must not
# become ids: measured on the first seed, they produced "the" — and a baseline entry
# "the" would have laundered every future inner failure that starts with that word.
_RUNNER_BARE_FAIL = re.compile(r"^\s*FAIL\s+(\S+(?:\.sh|\.py|\.bash)|\S+::\S+|\S+/\S+)\s*$")


def failing_ids(lines: list[str]) -> set[str]:
    """The failing units named in a run's output, as a set of identifiers.

    Two shapes are recognised, both stable: pytest's short summary
    (`FAILED path::test - msg`, `ERROR path::test`) and the domain runner's
    per-unit lines (`[N/M] FAIL file.sh (rc=1)`, or a bare `FAIL file.sh`).
    Everything else — including a shell test's inner `FAIL <sentence>` lines —
    is ignored, so an unrecognised runner yields an EMPTY set, and an empty set
    on a red run is treated as "cannot prove pre-existing", which blocks.
    """
    ids: set[str] = set()
    for ln in lines:
        m = _PYTEST_FAILED.match(ln)
        if m:
            ids.add(m.group(1))
            continue
        m = _RUNNER_UNIT_FAIL.match(ln) or _RUNNER_BARE_FAIL.match(ln)
        if m:
            ids.add(m.group(1).strip())
    return ids


# ─── what a run that did not finish still established () ─────────
#
# A timeout fails OPEN, and rightly: the clock running out says nothing about THIS close. But the warning said
# only "NOT verified" and a log path, as if a run stopped at unit 3 of 170 had established what one stopped at
# unit 165 had. The runner writes a `[N/M] <verdict> <unit>` line as each unit FINISHES, so the part that ran
# is a set of real verdicts, and a red among them is a finished red the timeout does not take back (rb-12259).
# The patterns are copied from the runner's own echo lines (guard-4285):
#   domain-tests: PLAN $PLANNED unit(s) — ...
#   [$UNIT/$PLANNED] PASS|FAIL|SKIPPED|QUARANTINED|INCOMPLETE <unit> ...
#   --- [$UNIT/$PLANNED] pytest batch (N files) ---       the batch is ONE unit, announced before it runs
#   domain-tests: INCOMPLETE — ran $UNIT of $PLANNED unit(s) before exiting.    its EXIT trap, which SIGTERM
#     last unit started: $LAST_UNIT                                             reaches and SIGKILL does not
# A failed unit's own output is indented behind `      | ` (the prefix failing_ids relies on too), so a line
# inside a unit's output matches none of them.
_RUNNER_PLAN = re.compile(r"^domain-tests: PLAN (\d+) unit\(s\)")
_RUNNER_RESULT = re.compile(r"^\[(\d+)/(\d+)\]\s+(PASS|FAIL|SKIPPED|QUARANTINED|INCOMPLETE)\s+(\S.*)$")
_RUNNER_BATCH_HEADER = re.compile(r"^--- \[(\d+)/\d+\] pytest batch\b")
_RUNNER_TRAILER = re.compile(r"^domain-tests: INCOMPLETE\W+ran (\d+) of (\d+) unit\(s\)")
_RUNNER_LAST_STARTED = re.compile(r"^\s+last unit started: (\S.*?)\s*$")


# A chunk of the pytest batch that FINISHED prints its own short summary, and the runner indents every line of a
# unit's output behind `_UNIT_OUTPUT_PREFIX`, so those FAILED lines match `_PYTEST_FAILED` (column 0) not at all. The
# column-0 copy is printed only when the whole batch ends, which a timed-out run never reaches, so its finished
# chunks' reds were dropped (). Node ids only (`path::test`): a shell unit's inner prose is not an id.
_PYTEST_FAILED_INDENTED = re.compile(r"^\s*\|\s+(?:FAILED|ERROR)\s+(\S+::\S+)")


def _finished_chunk_reds(lines: list[str]) -> set[str]:
    """Node ids a finished pytest chunk reported inside the runner's indented unit output."""
    ids: set[str] = set()
    for ln in lines:
        m = _PYTEST_FAILED_INDENTED.match(ln)
        if m:
            ids.add(m.group(1))
    return ids


def partial_verdict(lines: list[str]) -> dict | None:
    """What a run that never reached its summary established, read from the runner's own per-unit lines.

    None when the output holds neither a plan nor a unit line (a runner that is not the domain runner, or one
    stopped before it planned anything), so the caller says nothing it cannot back. Otherwise:
      planned, finished (units with a verdict), passed, failed, skipped (SKIPPED + QUARANTINED),
      not_certified (planned - finished: the unit it stopped in plus every unit it never reached),
      trailer (the runner's EXIT trap wrote its INCOMPLETE block),
      stopped_in (the unit that trap named, only when that unit started and has no verdict; None without the
      trailer, which is what a SIGKILL leaves, or when the stop fell between units),
      failing (sorted ids: the set failing_ids gives the ratchet).
    The pytest batch is ONE unit with ONE index. Its members' FAIL lines (a file gone before its chunk ran)
    share that index and are not units, and its own INCOMPLETE line (a chunk timed out) is not a verdict,
    so neither finishes it.
    """
    planned: int | None = None
    verdicts: dict[int, str] = {}
    batch_index: int | None = None
    started: int | None = None
    last_started: str | None = None
    for ln in lines:
        m = _RUNNER_PLAN.match(ln)
        if m:
            planned = int(m.group(1))
            continue
        m = _RUNNER_BATCH_HEADER.match(ln)
        if m:
            batch_index = int(m.group(1))
            continue
        m = _RUNNER_RESULT.match(ln)
        if m:
            if planned is None:
                planned = int(m.group(2))
            member = int(m.group(1)) == batch_index and not m.group(4).startswith("pytest batch")
            if not member and m.group(3) != "INCOMPLETE":
                verdicts[int(m.group(1))] = m.group(3)
            continue
        m = _RUNNER_TRAILER.match(ln)
        if m:
            started, planned = int(m.group(1)), int(m.group(2))
            continue
        m = _RUNNER_LAST_STARTED.match(ln)
        if m and started is not None:
            last_started = m.group(1)
    if planned is None:
        return None
    words = list(verdicts.values())
    return {"planned": planned, "finished": len(verdicts),
            "passed": words.count("PASS"), "failed": words.count("FAIL"),
            "skipped": words.count("SKIPPED") + words.count("QUARANTINED"),
            "not_certified": max(planned - len(verdicts), 0), "trailer": started is not None,
            "stopped_in": last_started if started is not None and started not in verdicts else None,
            "failing": sorted(failing_ids(lines) | _finished_chunk_reds(lines))}


def partial_report(lines: list[str], baseline: dict | None) -> tuple[dict | None, list[str]]:
    """(the partial verdict plus `new_failing`, the stderr lines that say it); (None, []) when there is none.

    `new_failing` is the finished reds absent from this box's baseline, or None when there is no baseline to
    compare with (the first run on a box: nothing can be called pre-existing)."""
    p = partial_verdict(lines)
    if p is None:
        return None, []
    known = {str(x) for x in baseline["failing"]} if baseline else None
    p["new_failing"] = sorted(set(p["failing"]) - known) if known is not None else None
    if p["stopped_in"]:
        where = f"It stopped in {p['stopped_in']}."
    elif p["trailer"]:
        where = "It stopped between units."
    else:
        where = "Its output does not name the unit it was on (no INCOMPLETE trailer)."
    out = [f"  PARTIAL RUN: {p['finished']} of {p['planned']} unit(s) finished ({p['passed']} passed, "
           f"{p['failed']} FAILED, {p['skipped']} skipped); {p['not_certified']} not certified. {where}"]
    if not p["finished"]:
        out.append("  No unit finished, so this close has no verdict on any of the suite.")
    elif p["failing"]:
        names = ", ".join(p["failing"][:8]) + (" ..." if len(p["failing"]) > 8 else "")
        if p["new_failing"] is None:
            judged = "This box has no baseline, so none of them can be called pre-existing."
        elif p["new_failing"]:
            fresh = ", ".join(p["new_failing"][:8]) + (" ..." if len(p["new_failing"]) > 8 else "")
            judged = f"{len(p['new_failing'])} not in this box's baseline: {fresh}."
        else:
            judged = "All of them are in this box's baseline."
        out.append(f"  Finished RED before it stopped (the timeout does not undo these): {names}. {judged}")
        out.append("  Run any you did not expect alone (STORAGE_BACKEND=local) to see whether this unit caused them.")
    else:
        out.append(f"  None of the {p['finished']} unit(s) that finished failed; the {p['not_certified']} not "
                   "certified are the only part of the suite this close has no verdict on.")
    return p, out


# ─── units whose file was GONE when the runner reached them () ───
#
# The pull sweep clears this box's copy of every world file the deletion record
# (world/deletions.jsonl) holds as deleted (_deletion_record.CLEARS_COPIES), and it can
# do so WHILE the suite runs. The runner plans its units once, at its start, so a
# recorded file cleared after that is reached as `bash <path>`, which prints one line and
# exits 127. That FAIL is not in the baseline, so the close was refused as a NEW red, in
# text that says the red is "NOT pre-existing" and never that the file was simply gone
# (measured on : four of four units of one recorded deletion).
#
# WHAT SEPARATES GONE FROM FAILED IS THE UNIT'S WHOLE OUTPUT, NOT ITS RC. Any unit can
# exit 127 on a missing command of its own, and that is a real red. The runner prefixes
# every line of a failed unit's output (), so a header is followed by exactly
# that unit's lines: a unit counts as gone only when they are ONE line, from the
# interpreter that could not open the unit's OWN file (same basename, in a `tests` dir).
# The check runs after the suite, on the run's output, so it also covers the sliver
# between any re-stat the runner could do and the moment its interpreter opens the file.
_UNIT_HEADER = re.compile(r"^\[\d+/\d+\]\s+FAIL\s+(\S+)\s+\((?:main\(\)-style,\s+)?rc=(\d+)\)\s*$")
_UNIT_OUTPUT_PREFIX = "      | "
# What each interpreter prints when it cannot open the file it was handed, keyed by the
# unit's rc: bash for a shell unit (127), python3 for a main()-style one (2).
_CANNOT_OPEN = {
    "127": re.compile(r"^bash: (.+): No such file or directory$"),
    "2": re.compile(r"^python3?: can't open file '(.+)': \[Errno 2\] No such file or directory$"),
}
_RUNNER_RED_LIST = re.compile(r"^Failed \(NOT quarantined\W+real reds\):\s*$")


def gone_units(lines: list[str]) -> list[tuple[str, str]]:
    """[(failing id, unit file name)] for each failed unit whose WHOLE output is one line
    saying its interpreter could not open the unit's own file."""
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        header = lines[i]
        i += 1
        m = _UNIT_HEADER.match(header)
        if not m:
            continue
        body: list[str] = []
        while i < len(lines) and lines[i].startswith(_UNIT_OUTPUT_PREFIX):
            body.append(lines[i][len(_UNIT_OUTPUT_PREFIX):])
            i += 1
        pat = _CANNOT_OPEN.get(m.group(2))
        hit = pat.match(body[0]) if pat and len(body) == 1 else None
        if not hit:
            continue
        where, name = posixpath.split(hit.group(1).replace("\\", "/"))
        if name == m.group(1) and posixpath.basename(where) == "tests":
            out.extend((uid, name) for uid in failing_ids([header]))
    return out


def runner_red_list(lines: list[str]) -> list[str] | None:
    """The names under the runner's closing `Failed (NOT quarantined — real reds):`
    header, or None when the run printed none (a runner without it cannot be
    cross-checked)."""
    for idx in range(len(lines) - 1, -1, -1):
        if _RUNNER_RED_LIST.match(lines[idx]):
            return [ln.strip() for ln in lines[idx + 1:] if re.match(r"^  \S", ln)]
    return None


def classify_gone(gone: list[tuple[str, str]], world_dir: Path,
                  scripts_dir: Path) -> tuple[list[tuple[str, str, dict]], list[tuple[str, str, str]]]:
    """Split `gone` into (vanished, still red).

    VANISHED needs both halves: the file is absent NOW, and the deletion record's newest
    row for its world-relative path is a delete. rows_at() decides which row is newest (a
    later restore row lifts a delete): one reader for the record, not a second parser. A
    record that cannot be read proves nothing, so it leaves the unit red."""
    try:
        import _deletion_record
        rows, err = _deletion_record.rows_at(world_dir)
    except Exception as e:  # noqa: BLE001 - an unreadable record is "not proven", never a pass
        rows, err = {}, e
    vanished: list[tuple[str, str, dict]] = []
    red: list[tuple[str, str, str]] = []
    for uid, name in gone:
        f = scripts_dir / "tests" / name
        row = rows.get(f.relative_to(world_dir).as_posix())
        if f.exists():
            red.append((uid, name, "its file is back on disk"))
        elif err is not None:
            red.append((uid, name, f"the deletion record could not be read: {err}"))
        elif isinstance(row, dict) and row.get("op") == "delete":
            vanished.append((uid, name, row))
        else:
            red.append((uid, name, "world/deletions.jsonl does not hold it as deleted"))
    return vanished, red


def _vanished_line(name: str, row: dict) -> str:
    goal = f", goal {row['goal']}" if row.get("goal") else ""
    return (f"[domain-suite-gate] VANISHED scripts/tests/{name}: planned, then gone when the runner "
            f"reached it (its interpreter could not open the file), and world/deletions.jsonl holds "
            f"it as deleted ({row.get('id')}, {row.get('ts')}{goal}). Counted like a self-skip, "
            "not as a red.")


# ─── the baseline (ratchet) ───────────────────────────────────────────────
#
# A world's suite may already be red before this gate exists (measured on the
# dev world: 2 real reds nobody had seen, in a 651 s run). Demanding GREEN would
# refuse every close on such a world until someone fixed reds that no close
# caused, so the verdict is a RATCHET, the audit-baselines shape: the failing
# set from the previous run is the baseline; a close blocks only on a red that
# is NOT in it (or on a collection error, which is never baseline-able); a run
# whose reds are a subset of the baseline passes AND shrinks the baseline to
# what still fails. The first run seeds it. The file is per box — the baseline
# describes what THIS box last saw, which is the honest scope.
#
# THAT PER-BOX SCOPE IS ENFORCED BY THE BASENAME BEING MACHINE-LOCAL, not by
# the write being "plain" (). Until 2026-08-31 this comment read "a
# plain write to the world mirror; on a synced world it stays local" — and the
# parenthetical was FALSE on any own-cloud deployment. The write IS plain, but
# the sync WALK picks the file up afterwards, so two boxes rewrote one shared
# S3 object. merge_handler_for("domain-suite-baseline.json") returns None, i.e.
# governed-store-write-classes class (b): nothing reconciles below the write, so
# the resulting fence is a PERMANENT wedge. Measured both-diverged for 123
# consecutive mirror sweeps on one box and 417 on another. Because the consumer is a
# GATE whose verdict is a ratchet, a foreign box's baseline mis-gates closes in
# BOTH directions: admitting a real regression the other box already carried, or
# blocking on a red this box never saw.
# The basename is now in owncloud_sync._EXCLUDE_NAMES, which makes the claim
# above true — _put short-circuits on _machine_local and writes local-only. If
# that entry is ever removed, this comment is false again and the wedge returns.

def _baseline_path(world_dir: Path) -> Path:
    return Path(world_dir) / "domain-suite-baseline.json"


def load_baseline(world_dir: Path) -> dict | None:
    try:
        doc = json.loads(_baseline_path(world_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("failing"), list) else None


def save_baseline(world_dir: Path, failing: set[str], rc: int, runner: str,
                  seconds: int | None = None) -> None:
    payload = {"recorded_at": datetime.now().isoformat(timespec="seconds"),
               "agent": os.environ.get("MIND_AGENT", "unknown"),
               "runner": runner, "rc": rc, "failing": sorted(failing)}
    if seconds is not None:
        payload["seconds"] = seconds  # the run's length, for the next run's announcement
    try:
        _baseline_path(world_dir).write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    except OSError as e:
        print(f"domain-suite-gate: baseline write failed: {e}", file=sys.stderr)


# ─── a plan this box keeps failing to finish () ────────────────
# The reason, and the constants, are at NO_VERDICT_FILE. The notes are one JSON object, {"runs": [...]}, oldest first.

def _no_verdict_path() -> Path:
    return RETAINED_LOG_DIR / NO_VERDICT_FILE


def _read_no_verdict() -> list[dict]:
    """The notes, oldest first; [] when the file is missing, unreadable or not a list of objects."""
    try:
        doc = json.loads(_no_verdict_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    runs = doc.get("runs") if isinstance(doc, dict) else None
    return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []


def _write_no_verdict(runs: list[dict]) -> None:
    """Replace the notes with the newest NO_VERDICT_KEEP of runs, or delete the file when there are none.

    Fail-open: a note that cannot be written only means the next close runs the suite, as it did before this file existed."""
    path = _no_verdict_path()
    try:
        if not runs:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"runs": runs[-NO_VERDICT_KEEP:]}, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        print(f"domain-suite-gate: no-verdict note write failed: {e}", file=sys.stderr)


def note_no_verdict(kind: str, selected: int, partial: dict | None, timeout: int, log: str | None) -> None:
    """Note one run that hit the bound: when, which kind of plan and its size in test files, and the pace it kept.

    partial is partial_report's verdict. A run whose output named no plan says nothing about its pace, so it notes nothing."""
    if not isinstance(partial, dict) or not isinstance(partial.get("planned"), int) or partial["planned"] < 1:
        return
    fresh = partial.get("new_failing")
    note = {"at": datetime.now().isoformat(timespec="seconds"), "kind": kind, "selected": selected,
            "planned": partial["planned"], "finished": partial.get("finished", 0), "failed": partial.get("failed", 0),
            "new_failing": len(fresh) if isinstance(fresh, list) else None, "bound": timeout}
    if log:
        note["log"] = str(log)
    _write_no_verdict(_read_no_verdict() + [note])


def _note_need(note: dict, kind: str, selected: int) -> float | None:
    """Seconds THIS plan needs at the pace the note's run kept; None when the note cannot say."""
    try:
        bound, planned, finished = (int(note[k]) for k in ("bound", "planned", "finished"))
        need = bound * planned / max(finished, 1)
        if kind == "scoped":
            then = int(note["selected"])
            if then < 1 or selected < 1:
                return None
            need *= selected / then
        return need
    except (KeyError, TypeError, ValueError):
        return None


def known_unfinishable(kind: str, selected: int, timeout: int, *, now: datetime | None = None):
    """(the notes that decide it, seconds the plan needs at the newest one's pace), or None when the suite should run.

    Armed when this box's newest NO_VERDICT_STREAK notes of this kind of plan each project THIS plan to NO_VERDICT_FACTOR
    bounds or more, and the newest is younger than NO_VERDICT_HORIZON. selected is the plan's size in test files, 0 for
    the whole suite: a whole plan is judged by whole runs and a scoped one by scoped runs, since the notes of one kind
    cannot size the other. A scoped note's pace scales by the ratio of the two sizes, the one thing known about two plans
    of one world. SKIP_SWITCH=0 answers None, and so does every doubt (too few notes, a field that is not a number, no
    readable stamp): the suite runs, as it did before the notes existed."""
    if (os.environ.get(SKIP_SWITCH) or "").strip() == "0":
        return None
    like = [r for r in _read_no_verdict() if r.get("kind") == kind][-NO_VERDICT_STREAK:]
    if len(like) < NO_VERDICT_STREAK:
        return None
    needs = [_note_need(r, kind, selected) for r in like]
    if any(n is None or n < NO_VERDICT_FACTOR * timeout for n in needs):
        return None
    newest = _parse_iso(like[-1].get("at"))
    if newest is None or (now or datetime.now()) - newest >= NO_VERDICT_HORIZON:
        return None
    return like, needs[-1]


def unfinishable_report(goal_id: str, notes: list[dict], need: float, timeout: int, plan: str) -> tuple[str, list[str]]:
    """(the verdict's reason, the stderr lines) for a close that does not start a plan this box's last runs show cannot finish."""
    newest = notes[-1]
    pace = " and ".join(f"{n.get('finished')} of {n.get('planned')}" for n in notes)
    when = " and ".join(str(n.get("at")) for n in notes)
    reason = (f"{plan}: not started, this box's last {len(notes)} runs of a plan like it each hit the bound with {pace} "
              f"unit(s) finished (about {round(need)}s needed here) — not a verdict on this close; fail-open")
    lines = [f"[domain-suite-gate] WARN the domain suite was NOT verified for {goal_id}: it was not started. This box's last "
             f"{len(notes)} runs of a plan like this one ({plan}), recorded {when}, each hit the {timeout}s bound with "
             f"{pace} unit(s) finished; at that pace "
             f"this plan needs about {round(need)}s, {need / timeout:.1f}x the bound, so a run would end with no verdict again."]
    failed = newest.get("failed")
    if isinstance(failed, int) and not isinstance(failed, bool) and failed > 0:
        fresh = newest.get("new_failing")
        judged = "this box has no baseline" if fresh is None else f"{fresh} not in this box's baseline"
        lines.append(f"  The newest of them had {failed} unit(s) FAILED among those it finished ({judged}); the timeout "
                     "did not undo them.")
    if newest.get("log"):
        lines.append(f"  Full run log of the newest (retained): {newest['log']}")
    stamp = _parse_iso(newest.get("at"))
    after = (stamp + NO_VERDICT_HORIZON).strftime("%Y-%m-%dT%H:%M:%S") if stamp else "the horizon"
    lines.append(f"  The first close after {after} runs the suite as a probe, and a run that ends in a verdict ends this. "
                 f"To run it now: set {SKIP_SWITCH}=0.")
    return reason, lines


# ─── ledger + telemetry ───────────────────────────────────────────────────

def _log_override(world_dir: Path, payload: dict) -> None:
    ledger = Path(world_dir) / "domain-suite-overrides.jsonl"
    try:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with open(ledger, "a", encoding="utf-8") as f:
            # ensure_ascii: the merge handler for this ledger splits it with
            # str.splitlines(), which a raw U+2028 or U+0085 inside a reason breaks.
            f.write(json.dumps(payload, ensure_ascii=True) + "\n")
    except OSError as e:
        print(f"domain-suite-gate: override ledger write failed: {e}", file=sys.stderr)


# What evaluate() learns about the ONE close it judges, for every firing it emits:
# "drained" when the completed-not-closed drain made the close, and "seconds" once
# the suite has run. It rides the firing's `extra`, which the gate-firing log
# stores in clear, unlike the hashed payload, so the cost of drained closes can be
# read from any box the log syncs to (). Reset at each evaluate().
_FIRING_EXTRA: dict = {}


def _emit(decision: str, goal_id: str, override: str | None, **fields) -> dict:
    doc = {"gate": GATE_ID, "decision": decision, "goal_id": goal_id}
    doc.update(fields)
    # "error" is this gate's own word for "could not complete, allowed"; the telemetry
    # enum has no such value (the bare string was coerced to fail_open, reason dropped).
    faulted = decision == "error"
    try:
        _gate_log(GATE_ID, "fail_open" if faulted else decision,
                  caller="iteration-close.sh do_verify",
                  trigger_matched=bool(fields.get("touched")),
                  payload={"goal_id": goal_id, "runner": fields.get("runner"),
                           "rc": fields.get("rc"), "touched": len(fields.get("touched") or []),
                           "peer_touched": len(fields.get("peer_touched") or [])},
                  override_reason=override if decision == "override" else None,
                  extra=dict(_FIRING_EXTRA) or None,
                  gate_error=fields.get("reason") if faulted else None)
    except Exception:  # noqa: BLE001 — telemetry must never break the gate
        pass
    print(json.dumps(doc, ensure_ascii=False))
    return doc


def _world_core_ref_advisory(goal_id: str, scripts_dir: Path, touched: list,
                             mine: set[str] | None, *, project_root: Path,
                             pre_suite_exit: bool = False) -> None:
    """: run world-core-ref-check.py () over the world scripts this close's
    unit wrote — the same population the suite gate just narrowed to (g-115-9084), or the whole
    changed set when the own-writes narrowing is blind (mine is None, the wide trigger).

    WHY HERE: the goal's reading item (2) needs firing counts from real closes — how often a
    world script saved while its core commit is off origin/main names a name origin/main lacks,
    and whether it named the right function. The close step is where the unit's own writes are
    known, and this gate is the one place both roles (worker Phase 4a and the reducer's verify)
    close through. ADVISORY in every branch: findings print to stderr and count in the verdict's
    extra (wcr_files/wcr_findings); the decision is NEVER changed. --strict stays unwired until
    the firing reading decides (g-391-54 item 3). Fail-open on its own errors, and silent when
    the checker is absent (a harness that copies a subset of core/scripts).
    """
    try:
        checker = SCRIPT_DIR / "world-core-ref-check.py"
        if not checker.is_file():
            return
        rels = sorted(mine) if mine is not None else [t[0] for t in touched]
        if not rels:
            return
        files = [str(scripts_dir / rel) for rel in rels]
        proc = subprocess.run(
            [sys.executable, checker.as_posix(), *files, "--root", project_root.as_posix()],
            capture_output=True, text=True, timeout=120, check=False)
        out = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        # The checker's own summary line ("[world-core-ref-check] files=... findings=...")
        # is not a finding; every other line is (a missing-name finding or an unparsed note).
        finding_lines = [ln for ln in out if not ln.startswith("[world-core-ref-check]")]
        if not pre_suite_exit:
            # The pre-suite call () prints and logs no verdict and may be followed
            # by the full call, which re-runs this; keep its stderr quiet so the lines are not
            # doubled, and let the full call's extra ride the verdict it emits.
            # The count rides EVERY verdict's extra (wcr_files/wcr_findings), clean runs
            # included, so the firing log can tell "ran, nothing found" from "never ran";
            # stderr only speaks when there is a finding to show.
            _FIRING_EXTRA.update(wcr_files=len(files), wcr_findings=len(finding_lines))
            for ln in finding_lines:
                print(f"[domain-suite-gate] world-core-ref-check advisory: {ln}",
                      file=sys.stderr, flush=True)
    except Exception as e:  # noqa: BLE001 — an advisory must never break the gate
        print(f"[domain-suite-gate] WARN world-core-ref-check could not run ({e}) — advisory skipped",
              file=sys.stderr, flush=True)


# Module-level alias, so a test can swap the advisory for a no-op (monkeypatch this name) and
# pin the exact extra keys a verdict carries without invoking the real checker. evaluate() calls
# it through this name, never the def above.
_world_core_ref_advisory_call = _world_core_ref_advisory


# ─── main ─────────────────────────────────────────────────────────────────

def evaluate(goal_id: str, source: str, since: datetime | None, override: str | None,
             timeout: int, world_dir: Path | None, *, ledger: Path | None = None,
             project_root: Path | None = None, drained: bool = False,
             pre_suite_exit: bool = False) -> int:
    _FIRING_EXTRA.clear()
    if drained:
        _FIRING_EXTRA["drained"] = True
    scripts_dir = _scripts_dir(world_dir)
    if scripts_dir is None or not has_domain_tests(scripts_dir):
        _emit("noop", goal_id, override, reason="no domain test suite under world scripts")
        return 0

    since_note = ""
    rec = None
    claim_start = None
    if since is None:
        rec = claim_record(goal_id, source)
        # The EARLIER of the first start and the current claim (). `claimed_at` is only
        # the current claim's stamp, so edits made under an earlier claim, then released and
        # re-claimed, are older than it: the close ran no suite and printed no line. `started` is
        # stamped once, at the first claim, and survives a release. Either one unreadable is ignored.
        # Both go through _parse_iso, which drops any zone suffix, so min() never meets an aware
        # time and a naive one (guard-4372).
        stamps = [_parse_iso((rec or {}).get(k)) for k in ("started", "claimed_at")]
        claim_start = stamps[1]
        since = min((t for t in stamps if t is not None), default=None)
        # A RECURRING goal's `started` is its first claim ever, weeks back (median 63 days across 's
        # 72 recurring goals, dry run 2026-11-06), so that window charged this session's writes for OTHER
        # units to this one and ran the suite (). Its occurrence opens at the current claim. A
        # release logged since the last achievement means an earlier claim of the SAME occurrence may have
        # made the edits, so the window stays as wide as above but opens no earlier than that achievement.
        # A `lastAchievedAt` that is unreadable or later than the claim (clock skew, a torn close) cannot
        # bound the occurrence: the wide window stands, the safe direction.
        if stamps[1] is not None and (rec or {}).get("recurring"):
            prior = _parse_iso(rec.get("lastAchievedAt"))
            if prior is not None and prior <= stamps[1]:
                logged = rec.get("release_negatives")
                releases = [_parse_iso(e.get("at")) for e in (logged if isinstance(logged, list) else []) if isinstance(e, dict)]
                if any(t is not None and t > prior for t in releases):
                    since = max(since, prior)
                    since_note = " (a recurring goal released since its last achievement: the window opens no earlier than that)"
                else:
                    since = stamps[1]
                    since_note = " (a recurring goal: the window opens at this occurrence's claim)"
        # : a TAKE-OVER opens the window at its own moment. `started`
        # is stamped once, at the FIRST claim, and survives a take-over (the
        # write path's setdefault keeps the original attempt time), so a window
        # opened at min(started, claimed_at) spans the DISPLACED session's whole
        # hold and charges its writes to this unit. A record carrying
        # displaced_claims was taken over, and its claimed_at IS the take-over
        # moment -- the window opens there. Same direction as the recurring
        # narrowing above, and it fires only when the take-over stamp postdates
        # the computed window (clock skew, or a displaced claim that was itself
        # taken over, keeps the wider window: the safe direction).
        # An entry with `ended` (: a release, a recurring close, a stale
        # claim taken back) is no take-over: the session that released may be the one
        # that claims again, and its earlier writes belong to this unit.
        displaced = (rec or {}).get("displaced_claims")
        if isinstance(displaced, list) and any(
                not (isinstance(e, dict) and e.get("ended")) for e in displaced):
            take_over = _parse_iso((rec or {}).get("claimed_at"))
            if take_over is not None and take_over > (since or take_over):
                since = take_over
                since_note = " (a take-over: the window opens at the take-over moment)"
        if since is None:
            since = datetime.now() - FALLBACK_WINDOW
            since_note = " (claimed_at unreadable; used the last 6 hours)"
    stamp = since.strftime("%Y-%m-%dT%H:%M:%S")
    touched = touched_since(scripts_dir, since)
    if not touched:
        _emit("noop", goal_id, override, reason="no domain script modified since " + stamp + since_note)
        return 0

    # Keep only the files THIS unit's sessions wrote (). mtime over a
    # fleet-synced tree answers "did anyone touch it", and about nine closes in
    # ten that fired were on a peer's file. The skip needs positive evidence
    # (own_writes); any blind spot it can see keeps the wide trigger, and says
    # why on the run line below. Why, and the failure direction chosen:
    # core/config/rationale/domain-suite-gate-own-writes.md.
    edit_log = ledger or edits_ledger(os.environ.get("MIND_AGENT"))
    diary_path = edit_log.parent / EXEC_DIARY if edit_log else None
    mine, unscoped_why = own_writes(scripts_dir, since,
                                    unit_sessions(rec, drained=drained, goal_id=goal_id, diary=diary_path), edit_log,
                                    project_root or PROJECT_ROOT, goal_id=goal_id, claim_start=claim_start,
                                    diary=diary_path)
    # : the advisory world-core-ref check over the unit's own world scripts, in BOTH
    # branches — narrowed (mine is a set) or the wide trigger (mine is None). Never refuses.
    # Module-level alias so tests can swap the whole advisory for a no-op and pin the exact
    # extra keys a verdict carries (guard-1082: a call, not an inferred one).
    _world_core_ref_advisory_call(goal_id, scripts_dir, touched, mine,
                                  project_root=project_root or PROJECT_ROOT,
                                  pre_suite_exit=pre_suite_exit)
    scope_note = ""
    drained_note = " (a drained close: the unit's sessions are the claim's, not the closer's)" if drained else ""
    if mine is None:
        scope_note = f" [not narrowed to this unit's own writes: {unscoped_why}]"
    else:
        peers = [t for t in touched if t[0] not in mine]
        touched = [t for t in touched if t[0] in mine]
        scope_note = ", all written by this unit's sessions"
        if not touched:
            peer_names = ", ".join(t[0] for t in peers[:3]) + (" ..." if len(peers) > 3 else "")
            basis = ("the edit log has no row for them" if claim_start is None else
                     "the edit log has no row for them, or only rows made while this session's claim record "
                     "had it on another goal")
            _emit("noop", goal_id, override, peer_touched=[t[0] for t in peers],
                  reason=f"{len(peers)} domain script(s) changed since {stamp}{since_note}, none written by "
                         f"this unit's sessions ({basis}): {peer_names}")
            print(f"[domain-suite-gate] not running the domain suite for {goal_id}: {len(peers)} domain "
                  f"script(s) changed since {stamp}{since_note} ({peer_names}) and this unit's sessions wrote "
                  f"none of them{drained_note}. A write made through Bash is not in the edit log: if this unit wrote a "
                  "domain script that way, run the suite yourself.", file=sys.stderr, flush=True)
            return 0

    # A SCOPED run (): only the test files that name what this unit changed.
    scoped, only, unmapped, n_tests, whole_why = scope_plan(scripts_dir, world_dir, touched)
    if scoped:
        _FIRING_EXTRA.update(scoped_selected=len(only), scoped_of=n_tests, scoped_unmapped=len(unmapped))
        if not only:
            names = ", ".join(t[0] for t in touched[:3]) + (" ..." if len(touched) > 3 else "")
            _emit("noop", goal_id, override, touched=touched, unmapped=unmapped,
                  reason=f"scoped: no domain test names the {len(touched)} changed file(s) ({names}); nothing to run")
            print(f"[domain-suite-gate] not running the domain suite for {goal_id}: no domain test names the "
                  f"{len(touched)} domain script(s) changed since the claim ({names}){scope_note}{drained_note}. "
                  "A test that names the file would make the next close check it.", file=sys.stderr, flush=True)
            return 0
        if unmapped:  # the part of this close that is NOT verified: say so, a scoped green is not a whole-suite green
            more = " ..." if len(unmapped) > 3 else ""
            scope_note += (f" [no domain test names {len(unmapped)} of them ({', '.join(unmapped[:3])}{more}), so only "
                           "the tests that sweep the live tree cover those]")
    elif whole_why:
        scope_note += f" [the whole suite: {whole_why}]"

    # A plan this box keeps failing to finish (): its last runs of a plan like this one each hit the bound with most
    # of their units undone, so a run now would pay the bound again for no verdict. Answered like the timeout it avoids
    # (decision error, rc 0, the close goes on with the NOT-verified WARN), and ahead of --pre-suite-exit's return: the
    # caller reads that rc 0 as this close's whole verdict, already logged, which this is.
    doomed = known_unfinishable("scoped" if scoped else "whole", len(only) if scoped else 0, timeout)
    if doomed:
        notes, need = doomed
        plan = f"scoped to {len(only)} of {n_tests} test files" if scoped else "the whole suite"
        reason, warn_lines = unfinishable_report(goal_id, notes, need, timeout, plan)
        _FIRING_EXTRA["no_verdict_notes"] = len(notes)
        _emit("error", goal_id, override, reason=reason, touched=touched, no_verdict=notes)
        for ln in warn_lines:
            print(ln, file=sys.stderr, flush=True)
        return 0

    if pre_suite_exit:
        # : the caller asks before paying for the suite, so the close's cheap
        # refusing gates can refuse first. Nothing is logged here (guard-502 holds per
        # close, not per call): the call without the flag logs this close's verdict, and
        # a refusal in between is logged by the gate that refused.
        scoped_note = f" (scoped to {len(only)} of {n_tests} test files)" if scoped else ""
        print(f"[domain-suite-gate] the domain suite would run for {goal_id}{scoped_note}: {len(touched)} domain "
              f"script(s) changed since the claim{scope_note}{drained_note}. Returned before it "
              "started (--pre-suite-exit).", file=sys.stderr, flush=True)
        return PRE_SUITE_EXIT

    _, runner_label = runner_command(scripts_dir)
    roots = private_roots(world_dir)
    before = private_files(roots)
    # SAY SO BEFORE THE SUITE STARTS (). Measured 2026-09-23 on two worker
    # Bodies: this run took 12-15 min, their shell tool allowed 10 at most, and with
    # nothing saying the close was running a suite they killed it 8 times, then wrote
    # the goal status by hand. stderr reaches the caller's output (do_verify does not
    # redirect it), so the line is there for any reader of the call's output so far.
    last = (load_baseline(world_dir) or {}).get("seconds")
    names = ", ".join(t[0] for t in touched[:3]) + (" ..." if len(touched) > 3 else "")
    expect = f"up to {timeout // 60} min"
    if isinstance(last, int) and not isinstance(last, bool) and not scoped:  # the baseline's time is a whole run's
        took = "under a minute" if last < 60 else f"{round(last / 60)} min"
        expect += f"; the last run on this box took {took}"
    what = (f"{len(only)} of the world's {n_tests} domain test files (those that name what changed)" if scoped
            else "the world's domain suite")
    print(f"[domain-suite-gate] running {what} before this close, because "
          f"{len(touched)} domain script(s) changed since the claim ({names}){scope_note}{drained_note}. "
          f"Expect {expect}. It is not hung: let it finish.", file=sys.stderr, flush=True)
    started = time.monotonic()
    rc, tail, failing, log, lines = run_suite(scripts_dir, timeout, goal_id, only=only if scoped else None)
    seconds = round(time.monotonic() - started)
    _FIRING_EXTRA["seconds"] = seconds
    if rc is not None and rc not in (3, 4):
        _write_no_verdict([])  # the suite answered (a verdict or a collection error): this box can finish a plan, the notes end
    if scoped and not any(ln.startswith(SCOPE_LINE) for ln in lines):
        # The runner hook ran everything (one older than ): judge it as the whole run it was.
        scoped = False
        for k in ("scoped_selected", "scoped_of", "scoped_unmapped"):
            _FIRING_EXTRA.pop(k, None)
        print("[domain-suite-gate] the world runner did not honour the selection, so this was a whole run",
              file=sys.stderr, flush=True)
    tag = f"scoped to {len(only)} of {n_tests} test files: " if scoped else ""
    changes = classify_private_changes(before, private_files(roots))
    clobbered = changes["content_changed"]
    if clobbered:
        # CONTENTS really differ (or the file vanished). This is the case the hard
        # refusal was always meant for, and now the only one that reaches it.
        why = (f"{len(clobbered)} credential-shaped file(s) outside the suite's own tree CHANGED CONTENT "
               "during the domain-suite window: "
               + ", ".join(clobbered[:4]) + (" ..." if len(clobbered) > 4 else "")
               + " — verified by sha256, not by mtime")
        _emit("block", goal_id, override, reason=why, runner=runner_label, rc=rc, touched=touched,
              clobbered=clobbered, tail=tail, log=log)
        print("", file=sys.stderr)
        print(f"[domain-suite-gate] ✖ REFUSED status=completed for {goal_id}: {why}.", file=sys.stderr)
        print("  Restore each file from its backup or upstream source of truth FIRST (the run may have", file=sys.stderr)
        print("  replaced a live token with a fixture), then make the persistence path overridable and", file=sys.stderr)
        print("  point the tests at a tmp path (guard-5541). --override-domain-suite does not apply here:", file=sys.stderr)
        print("  a rewritten credential is never pre-existing.", file=sys.stderr)
        print("  ATTRIBUTION CAVEAT: this brackets a TIME WINDOW, so it establishes that the contents", file=sys.stderr)
        print("  changed while the suite ran — NOT that the suite changed them. On a live multi-agent", file=sys.stderr)
        print("  box a concurrent writer satisfies it identically. Confirm before repointing a test.", file=sys.stderr)
        return 1
    # Signature moved but the CONTENTS did not (or could not be compared). Warn with
    # what was actually observed and let the close proceed: a hard refusal here is
    # the  wedge — unoverridable, unreproducible by the bisect it implies,
    # and raised over a file that is provably intact.
    if changes["touched"] or changes["unverifiable"]:
        if changes["touched"]:
            print(f"[domain-suite-gate] ⚠ {len(changes['touched'])} credential-shaped file(s) were TOUCHED "
                  "during the suite window — sha256 UNCHANGED, so nothing was lost: "
                  + ", ".join(changes["touched"][:4])
                  + (" ..." if len(changes["touched"]) > 4 else ""), file=sys.stderr)
        if changes["unverifiable"]:
            print(f"[domain-suite-gate] ⚠ {len(changes['unverifiable'])} credential-shaped file(s) moved and "
                  "their contents could NOT be compared (unreadable, or past the hash ceiling); this is "
                  "UNKNOWN, not a clean bill: "
                  + ", ".join(changes["unverifiable"][:4])
                  + (" ..." if len(changes["unverifiable"]) > 4 else ""), file=sys.stderr)
        print("  Not blocking the close. Who wrote it is NOT measured — the predicate brackets a time "
              "window, not a cause.", file=sys.stderr)
    if rc in (0, 5):
        note = "" if rc == 0 else " (pytest collected no tests)"
        if not scoped:  # the baseline describes a whole run; a scoped run never rewrites it ()
            save_baseline(world_dir, set(), rc, runner_label, seconds)
        _emit("pass", goal_id, override, reason=tag + "domain suite green" + note, runner=runner_label,
              rc=rc, touched=touched)
        return 0

    # Gate faults fail OPEN: a suite that cannot finish in `timeout`, a pytest
    # internal error (3) or usage error (4) say nothing about THIS close.
    if rc is None or rc in (3, 4):
        why = tag + (f"domain suite exceeded {timeout}s" if rc is None else f"pytest rc={rc} (internal/usage error)")
        # What the part that ran established (): the close reads this, not the retained log.
        try:
            partial, partial_lines = partial_report(lines, load_baseline(world_dir))
        except Exception as e:  # noqa: BLE001 — a fault here must not take the warning below with it
            partial, partial_lines = None, [f"  (the partial verdict could not be read: {type(e).__name__}: {e})"]
        if partial:
            _FIRING_EXTRA["units_finished"] = partial["finished"]
            _FIRING_EXTRA["units_planned"] = partial["planned"]
        if rc is None:
            note_no_verdict("scoped" if scoped else "whole", len(only) if scoped else 0, partial, timeout, log)
        _emit("error", goal_id, override, reason=why + " — not a verdict on this close; fail-open",
              runner=runner_label, rc=rc, touched=touched, tail=tail, log=log,
              **({"partial": partial} if partial else {}))
        print(f"[domain-suite-gate] WARN {why}; the domain suite was NOT verified for {goal_id}", file=sys.stderr)
        for note in partial_lines:
            print(note, file=sys.stderr)
        # A fail-open fault is the case where the tail says LEAST — a timeout's
        # last 25 lines are wherever the run happened to be when the clock ran
        # out, which is not where it went wrong. So name the retained log here
        # too, not only on the block path ().
        if log:
            print(f"  Full run log (retained): {log}", file=sys.stderr)
        return 0

    # Units the deletion record cleared between the runner's plan and the moment it
    # reached them are not failing tests (; why, and how "gone" is told from
    # "failed": see gone_units). A collection error is never lifted by this.
    vanished: list[tuple[str, str, dict]] = []
    still_gone: list[tuple[str, str, str]] = []
    vx: dict = {}
    if rc != 2:
        vanished, still_gone = classify_gone(gone_units(lines), world_dir, scripts_dir)
    if vanished:
        names = {n for _, n, _ in vanished}
        real = failing - {uid for uid, _, _ in vanished}
        listed = runner_red_list(lines)
        if not real and (not listed or set(listed) - names):
            # Nothing else is NAMED red, but the runner's own list of reds is missing or holds
            # more than these units (an accounting mismatch, a unit this reader cannot
            # attribute), so the gate cannot show the run was clean apart from them: they
            # count as before, with the reason on the refusal.
            still_gone += [(uid, n, "the run's own list of reds is missing or holds more than these units")
                           for uid, n, _ in vanished]
            vanished = []
        else:
            vx = {"vanished": sorted(f"scripts/tests/{n}" for n in names)}
            _FIRING_EXTRA["vanished"] = len(names)
            for _, n, row in vanished[:8]:
                print(_vanished_line(n, row), file=sys.stderr)
            if len(vanished) > 8:
                print(f"[domain-suite-gate] ... and {len(vanished) - 8} more VANISHED", file=sys.stderr)
            if not real:
                if not scoped:
                    save_baseline(world_dir, set(), rc, runner_label, seconds)
                _emit("pass", goal_id, override, reason=f"{tag}domain suite green except {len(names)} planned unit(s) "
                      "VANISHED (cleared by the deletion record after the runner planned them): "
                      + ", ".join(sorted(names)[:6]) + (" ..." if len(names) > 6 else ""),
                      runner=runner_label, rc=rc, touched=touched, **vx)
                return 0
            failing = real

    baseline = load_baseline(world_dir)
    # The units this block is actually about, recorded verbatim in the override
    # ledger below. Without them the ledger holds only `why` (truncated at 6
    # entries with " ...") and a free-text claim, so no later reader can check
    # whether an override was honest — measured 2026-08-30 on a live 8-worker
    # fleet: 7 of 12 refusals overridden, every one asserting the reds were
    # "pre-existing", with the asserted count wandering 54 -> 66 -> 44 -> 47 ->
    # 43 across seven hours (the true figure was 25). An unverifiable audit
    # field is not an audit field.
    blocking_units: list[str] = []
    if rc == 2 or not failing:
        why = ("domain suite could not COLLECT (rc=2: an import or syntax error in a test module)"
               if rc == 2 else f"domain suite RED (rc={rc}) and no failing unit could be identified from its output")
    elif baseline is None:
        # First run on this box: what is red now predates this gate — EXCEPT a
        # red sitting in a file THIS unit touched, which the seed must not
        # launder. Measured on the first live seed of a deployment (2026-08-29):
        # 63 reds recorded, 2 of them in a test file the closing unit had
        # written 20 minutes earlier. Those block; the rest are recorded and
        # the ratchet starts here, not at green.
        touched_files = {t[0] for t in touched}
        touched_names = {Path(t[0]).name for t in touched}
        own = sorted(f for f in failing
                     if f.split("::")[0] in touched_files or Path(f.split("::")[0]).name in touched_names)
        if not own:
            if not scoped:  # scope_plan never scopes without a baseline; a subset must not seed one either way
                save_baseline(world_dir, failing, rc, runner_label, seconds)
            _emit("pass", goal_id, override, reason=f"seeded baseline: {len(failing)} pre-existing red(s) recorded, "
                  "later closes block only on NEW reds", runner=runner_label, rc=rc, touched=touched,
                  failing=sorted(failing), **vx)
            return 0
        blocking_units = own
        why = (f"no baseline yet, and {len(own)} red(s) sit in files THIS unit touched, so they cannot be "
               "called pre-existing: " + ", ".join(own[:6]) + (" ..." if len(own) > 6 else "")
               + f" ({len(failing) - len(own)} other red(s) will be recorded once these are fixed)")
    else:
        new_reds = sorted(failing - set(baseline["failing"]))
        if not new_reds:
            if not scoped:  # a subset never ratchets the whole run's baseline
                save_baseline(world_dir, failing, rc, runner_label, seconds)  # ratchet: only what still fails
            _emit("pass", goal_id, override, reason=f"{tag}{len(failing)} pre-existing red(s), none new since "
                  f"{baseline.get('recorded_at', '?')} "
                  f"({'baseline unchanged: a scoped run' if scoped else 'baseline ratcheted'})",
                  runner=runner_label, rc=rc, touched=touched, failing=sorted(failing), **vx)
            return 0
        blocking_units = new_reds
        why = (f"domain suite has {len(new_reds)} NEW red(s) not in the baseline of "
               f"{baseline.get('recorded_at', '?')}: " + ", ".join(new_reds[:6])
               + (" ..." if len(new_reds) > 6 else ""))
    why = tag + why
    if override:
        _log_override(world_dir, {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "goal_id": goal_id, "agent": os.environ.get("MIND_AGENT", "unknown"),
            "reason": override, "runner": runner_label, "rc": rc,
            "touched": [t[0] for t in touched], "why": why,
            # The full blocking set, untruncated — what the claim in `reason`
            # can be checked against later. Empty means no unit was
            # identifiable (a collection error), which is never overridable.
            "blocking_units": blocking_units,
            "baseline_recorded_at": (baseline or {}).get("recorded_at"),
        })
        _emit("override", goal_id, override, reason=why + " — overridden: " + override,
              runner=runner_label, rc=rc, touched=touched, tail=tail, log=log, **vx)
        return 0

    # Blocking units whose file was already gone when the runner reached them ():
    # the refusal below says so, because "NOT pre-existing" alone sent a reader to a
    # 20-minute re-run or an override when the file was simply absent.
    gone_blocking = [(n, why_gone) for uid, n, why_gone in still_gone if uid in blocking_units]
    gx = {"gone": [f"scripts/tests/{n}" for n, _ in gone_blocking]} if gone_blocking else {}
    _emit("block", goal_id, override, reason=why, runner=runner_label, rc=rc, touched=touched, tail=tail, log=log,
          **gx, **vx)
    print("", file=sys.stderr)
    print(f"[domain-suite-gate] ✖ REFUSED status=completed for {goal_id}: {why}, and "
          f"{len(touched)} domain script(s) changed since this goal's claim "
          f"({since.strftime('%Y-%m-%dT%H:%M:%S')}{since_note}):", file=sys.stderr)
    for rel, mt in touched[-12:]:
        print(f"    {rel}  ({mt})", file=sys.stderr)
    if len(touched) > 12:
        print(f"    ... and {len(touched) - 12} more", file=sys.stderr)
    print(f"  Runner: {runner_label}. Last lines of the run:", file=sys.stderr)
    for ln in tail[-12:]:
        print("    " + ln[:200], file=sys.stderr)
    # NAME THE FULL LOG (). The tail above is 25 lines of a ~97-unit
    # run, so a failure partway through is not in it. Until this line existed the
    # only copy was deleted at the end of run_suite and the reader had no way to
    # know more had ever existed.
    if log:
        print(f"  FULL RUN LOG (retained): {log}", file=sys.stderr)
    else:
        print("  Full run log could NOT be retained — the tail above is all there is.", file=sys.stderr)
    if gone_blocking:
        print("  FILE GONE, NOT A FAILED TEST: the runner reached these planned units and their interpreter", file=sys.stderr)
        print("  could not open the unit's own file (that was the unit's only output), so no test of it ran:", file=sys.stderr)
        for n, why_gone in gone_blocking[:8]:
            print(f"    scripts/tests/{n}  ({why_gone})", file=sys.stderr)
        if len(gone_blocking) > 8:
            print(f"    ... and {len(gone_blocking) - 8} more", file=sys.stderr)
        print("  A run plans from the files on disk, so the next run leaves out a file that is still gone;", file=sys.stderr)
        print("  if the file should exist, restore it.", file=sys.stderr)
    print("  Fix the suite, then close again. A collection error is almost always an import that", file=sys.stderr)
    print("  no longer resolves: restore the symbol in the module, or update the test if the rename", file=sys.stderr)
    print("  was deliberate and every importer moved. Re-run it yourself first:", file=sys.stderr)
    print('    cd "$WORLD_PATH/scripts" && STORAGE_BACKEND=local python3 -m pytest -q', file=sys.stderr)
    # "PRE-EXISTING" IS NOT AN AVAILABLE RATIONALE HERE, and this text used to
    # invite it. Every blocking branch above has ALREADY excluded the reds it
    # knew about: the baseline holds the previous run's failing set, so a red
    # that reaches this point is by construction either NEW to it or sitting in
    # a file this very unit touched. Telling the operator to override when "the
    # red is PRE-EXISTING" therefore named the one condition that cannot be true
    # at this line — and the fleet answered exactly as instructed. Measured
    # 2026-08-30 across 8 workers: 7 of 12 refusals overridden, every single
    # justification asserting "pre-existing", one of them reading "all 47 NEW
    # reds are pre-existing failures". The operators were honest; the prompt was
    # wrong. Name the real alternative causes instead, so the claim is one a
    # later reader can check against `blocking_units` in the ledger.
    print("  These reds are NOT pre-existing — the baseline already excluded every red it knew", file=sys.stderr)
    print("  about, so do not override by calling them that. Override only when another cause is", file=sys.stderr)
    print("  identifiable, and NAME it:", file=sys.stderr)
    print("    - a concurrent unit or an out-of-scope commit broke it (name the agent/goal/sha)", file=sys.stderr)
    print("    - the unit is flaky or environment-dependent, not caused by any code change", file=sys.stderr)
    print('    --override-domain-suite "<goal-id>: <named cause>, not this close"', file=sys.stderr)
    print("  (appended to world/domain-suite-overrides.jsonl). Never override a collection error.", file=sys.stderr)
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", default="world", choices=["world", "agent"])
    ap.add_argument("--since", default=None, help="ISO timestamp; overrides the goal's window (the earlier of started and claimed_at; a recurring goal's: its current claim)")
    ap.add_argument("--override", default=None, help="justification; turns a block into a logged pass")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--drain", action="store_true",
                    help="a close by the completed-not-closed drain, whose closer ran none of the unit "
                         "(g-375-146): only the claim's sessions count as the unit's")
    ap.add_argument("--pre-suite-exit", action="store_true",
                    help="exit 4 instead of running the suite, printing and logging no verdict "
                         "(g-115-13103); every other path is unchanged")
    args = ap.parse_args(argv)
    since = _parse_iso(args.since) if args.since else None
    if args.since and since is None:
        print(f"domain-suite-gate: --since {args.since!r} is not an ISO timestamp", file=sys.stderr)
        return 2
    try:
        return evaluate(args.goal, args.source, since, args.override, args.timeout, WORLD_DIR,
                        drained=args.drain, pre_suite_exit=args.pre_suite_exit)
    except Exception as e:  # noqa: BLE001 — fail OPEN: a broken gate must not wedge a close
        _emit("error", args.goal, args.override, reason=f"gate error, fail-open: {type(e).__name__}: {e}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
