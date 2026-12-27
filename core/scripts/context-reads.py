#!/usr/bin/env python3
"""Context read deduplication engine for <agent>/session/context-reads.txt.

Tracks which files have been loaded into the LLM's context window since the
last autocompact. Prevents redundant Read tool calls from re-loading identical
file content into context.

Subcommands:
  gate <file_path>           Exit 0 (allow) or exit 2 + message (block re-read)
  record <file_path>         Append path to tracker if in scope
  invalidate <file_path>     Remove path from tracker (file was modified);
                             --keep-if-stamped keeps it while the file is the copy handed
  check <name1> [name2] ...  Batch check: print convention paths NOT yet tracked
  check-file <path1> [...]   Check if arbitrary file paths are tracked (print untracked);
                             --stamp records what it printed as handed (item 359)
  clear                      Delete tracker file
  status                     Print tracker contents

Session scoping:
  The --session-id flag (passed by hook wrappers) scopes the tracker to the
  current Claude Code session; a caller that omits it falls back to MIND_SID
  (g-115-8976). Every session with a per-session dir owns its tracker,
  sessions/<sid>/body-context-reads.txt (g-115-11179), so concurrent sessions
  of one agent never share one. The agent-wide session/context-reads.txt is
  left for a caller with no session id or no per-session dir; there a new
  session auto-clears the previous one's data. This prevents gating files that
  are NOT in the current context window.

Engine split (g-115-12620 u21):
  Every subcommand now DELEGATES to `context_reads.py` (the underscore twin) —
  an importable, side-effect-free engine that also serves the daemon's
  POST /v1/hooks/eval. This file keeps the process-shaped parts that belong to
  a short-lived hook subprocess: the 10 s self-destruct timer (Windows does
  not propagate SIGTERM from a killed bash parent to the Python child), the
  stdout/stderr reconfigure, the argparse surface, and the module-level path
  constants below — which double as the live oracle surface the exec-loaders
  and tests read (TRACKED_PREFIXES, TRACKED_FILES, ADVISORY_EXTRA_PREFIXES,
  PROJECT_ROOT, WORLD_DIR, the 1-arg predicates, read_tracker, read_provenance,
  _read_tracker_split). Those constants are built from the SAME `_paths` values
  as the engine's module-level Scope (_SCOPE), so the oracle and the behaviour
  agree by construction.
"""

import argparse
import os
import sys
import threading
from pathlib import Path

# Self-destruct after 10s — prevents zombie processes when the parent hook wrapper
# is killed by timeout but Python child survives (Windows doesn't propagate SIGTERM
# from bash to Python subprocesses).
# MUST be daemon=True so normal exit isn't blocked waiting for the timer.
# Armed only when run as a script: an in-process import (a test, the daemon) must not start a
# 10 s bomb that os._exit(0)s the importer with no traceback ().
if __name__ == "__main__":
    _timer = threading.Timer(10, lambda: os._exit(0))
    _timer.daemon = True
    _timer.start()

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from _paths import (
    PROJECT_ROOT, WORLD_DIR, AGENT_DIR, CONFIG_DIR, AGENT_NAME, MIND_DATA_DIR, agent_session_dir,
    agents_root, read_agent_conf,
)

import context_reads as _engine

SESSION_DIR = AGENT_DIR / "session" if AGENT_DIR else None


def tracker_path(session_id=None):
    """Effective context-reads tracker path: one tracker per SESSION ().

    Any session whose per-session dir exists (agents/<agent>/sessions/<sid>/,
    created by its Phase 2.6 binding) gets sessions/<sid>/body-context-reads.txt.
    That covers a forked worker Body (Phase 1D, g-306-64) AND the reducer and
    every reader/assistant session. Only a caller with no session id, or a
    session with no per-session dir (a legacy .active-agent-<SID> binding), uses
    the agent-wide singleton session/context-reads.txt.

    WHY THE DIR, NOT THE FORKED WM. Until g-115-11179 the discriminator was the
    forked body-WM file, so only a worker Body had its own tracker. Every other
    session of the agent shared the singleton, and _read_tracker_split unlinks
    it on each session-id mismatch: two live same-agent sessions erased each
    other's read records on every hook call (measured 2026-09-27, three alpha
    sessions on one box). The file keeps its "body-" name so a worker's tracker
    path did not move.

    Resolved per-call (NOT a frozen module constant — the g-306-68 PEP-562
    lesson) because session_id is only known at command dispatch, AND because
    the Read/Edit hooks get no Body env from bash-agent-inject.py (it only
    prepends env to Bash-TOOL commands). The session is detected from its dir.
    """
    return _engine.tracker_path(_SCOPE, session_id)

SESSION_HEADER_PREFIX = "#session:"

# Marker for a RANGED read (offset/limit/pages). Such a read is real evidence the
# file was opened, but only PARTIAL evidence of context — read-before-edit.md
# Rule 1 counts it "only if it covers the region being edited", which no gate can
# evaluate (Edit carries old_string, never a line range). So the two consumers
# deliberately diverge ():
#
#   read_tracker()        FULL only  -> cmd_gate, the BLOCKING dedup gate,
#                                       and cmd_check (a partly-read convention
#                                       is not a loaded convention)
#   _read_tracker_split() both sets  -> cmd_check_file, the non-blocking advisory,
#                                       which must tell the two states apart
#
# Keeping partials out of read_tracker is the load-bearing half. Were a ranged
# peek allowed to satisfy the dedup gate, the follow-up WHOLE-file read would be
# refused as "Already in context" — losing the very context the peek lacked, and
# colliding with verify-before-assuming.md's re-verify mandate. Recording ranged
# reads at all is the other half: without it the advisory claimed "has not been
# Read" for a file just read, on every large file (a large file is exactly the one
# read with offset/limit), and read-before-edit.md Rule 4 names that
# desensitization as the specific harm.
PARTIAL_PREFIX = "#partial:"

# Marker for a PROVENANCE entry — a thing RETRIEVED this session that is not a
# local file read: a WebFetch/WebSearch URL, a tree-node key, a board message.
# Entry body is "<kind>|<iso-ts>|<value>" (split on the first two pipes only, so
# a value may itself contain them).
#
# These share the tracker file to inherit its session-scoping, its self-healing
# session-mismatch delete, and its per-session routing — one file, one lifecycle.
# But they are NOT reads of a tracked path, so `_read_tracker_split` drops them
# on the floor before its full/partial fork. That exclusion is load-bearing for
# the same reason PARTIAL_PREFIX's is: `full` feeds read_tracker(), and
# read_tracker() feeds cmd_gate — the BLOCKING dedup gate. A marker line landing
# in `full` would put a URL into the set of "files already in context" and print
# it from cmd_check_file as though it were an unread path. The default branch
# there is `else: full.add(line)`, i.e. it admits ANYTHING unrecognised, so a new
# prefix is only excluded by being excluded EXPLICITLY.
PROVENANCE_PREFIX = "#prov:"

# Scope filter: only these path prefixes are tracked. Kept as literal constants
# (not just aliases of _SCOPE) for two consumers: the fast-path scope test reads
# them as the live oracle for the wrappers' pure-bash necessary-condition
# filter, and test_context_reads_compact_summary_tracked.py greps THIS file for
# the TRACKED_FILES literal (the anti-drift pin). Both are built from the same
# `_paths` values as _SCOPE, so the oracle and the engine agree by construction.
TRACKED_PREFIXES = [
    str(CONFIG_DIR),
    str(PROJECT_ROOT / ".claude" / "skills"),
]
# WORLD_DIR is None on UNINITIALIZED first-run (no local-paths.conf yet).
# Guard so /start can run load-conventions / context-reads without crashing
# before Phase B writes the conf. Mirrors the SESSION_DIR / AGENT_DIR pattern
# above and the AGENT_DIR pattern in TRACKED_FILES below.
if WORLD_DIR:
    TRACKED_PREFIXES.extend([
        str(WORLD_DIR / "knowledge" / "tree"),
        str(WORLD_DIR / "conventions"),
    ])

# Individual files tracked outside any tracked prefix.
#
# BOTH compact files must be listed, and the summary was missing for as long as
# it has existed (). `load-aspirations-compact.sh` emits the SUMMARY
# path (its line 108) and invalidates the SUMMARY path (its line 102), but only
# the full compact was named here — and the summary lives under
# agents/<agent>/session/, which matches no TRACKED_PREFIXES. So
# is_in_scope_advisory() returned False for it and cmd_check_file `continue`d,
# printing NOTHING on rc=0 **unconditionally, on every invocation, for every
# agent, on every box** — not the intended "already read, reuse it" dedup.
# Every caller follows `IF path returned: Read it`, so the IF never fired and
# the loop proceeded with no portfolio in context: precheck could not compute
# active_count, strategic-scan S1 reviewed zero recurring goals, S3/S4a computed
# over an empty list — each reporting a clean pass (the rb-245 vacuous-zero
# family, sitting on a loader most major loop phases depend on). Measured
# 2026-08-11 (zeta, uname -r 6.8.0-136-generic) with a positive
# control: check-file on aspirations-compact.json printed 60 bytes while
# check-file on aspirations-compact-summary.json printed 0, same session, same
# tracker state, only the filename differing.
#
# cmd_invalidate gates on this SAME list, which is what proves the omission was
# an oversight rather than a design choice: the wrapper already invalidates the
# summary on regeneration, and that call had been a silent no-op too.
#
# Adding an entry here widens is_in_scope (the BLOCKING re-read gate) as well as
# is_in_scope_advisory (guard-2601 — check the wider caller before extending a
# shared predicate). That is correct and not a new posture: the full compact
# beside it already carries exactly these semantics, as does load-tree-summary's
# _summary.json via TRACKED_PREFIXES. A generated cache is precisely what the
# re-read dedup is for, and regeneration clears it via the invalidate above.
TRACKED_FILES = [
    str(AGENT_DIR / "session" / "aspirations-compact.json"),
    str(AGENT_DIR / "session" / "aspirations-compact-summary.json"),
] if AGENT_DIR else []

# Advisory-ONLY extension prefixes (). The read-before-edit ADVISORY
# (pre-edit-context-gate.sh -> check-file) plus the RECORDER should cover
# framework-CODE edits, which concentrate in core/scripts/ — the surface where
# the loop self-evolves the framework and where stale-context edits after an
# autocompact are most costly. But the BLOCKING re-read dedup gate (cmd_gate,
# exit 2) MUST NOT extend here: blocking a whole-file re-read of a script the
# agent just edited would collide with verify-before-assuming.md's mandated
# "re-verify after linter/user notification" (a required whole-file re-read
# would be refused as "already in context"). So these prefixes widen ONLY the
# recorder + advisory scope; cmd_gate keeps the narrow TRACKED_PREFIXES. Net:
# core/scripts reads ARE recorded (giving the advisory signal) but are NEVER
# dedup-blocked, and — because invalidate leaves them recorded across the agent's
# own edits — a consecutive follow-up edit does NOT mis-fire a false advisory.
# (.claude/rules/** is a deliberate future candidate — also framework-text and
# currently silent per read-before-edit.md Rule 4 — added here only if the same
# stale-context miss pattern is observed there; scoped out of .)
ADVISORY_EXTRA_PREFIXES = [
    str(PROJECT_ROOT / "core" / "scripts"),
]

# The string constants the subcommands document against. The engine owns the
# live values (it is the code path); the CLI aliases them so an exec-loader
# that reads them off this module sees the same values.
PROVENANCE_KINDS = _engine.PROVENANCE_KINDS
DELIBERATE_RETRIEVAL_KINDS = _engine.DELIBERATE_RETRIEVAL_KINDS
DEFAULT_PULSE_THRESHOLD = _engine.DEFAULT_PULSE_THRESHOLD
PULSE_ADVISORY = _engine.PULSE_ADVISORY


def _write_roots():
    """AGENT_WRITE_PATH roots for the RECORDER's product-repo tier ().

    Computed ONCE at import: the conf is written once at /start and never
    changes for the agent's life, so freezing is behaviour-identical to the
    pre-split per-call re-read. Fail-open to () on any resolution problem
    (today's behaviour: not recorded), mirroring the original bare except.
    """
    try:
        from _path_roots import compute_allowed_roots
        return tuple(root for label, root
                     in compute_allowed_roots("", read_agent_conf())
                     if label == "AGENT_WRITE_PATH")
    except Exception:
        return ()


# The module-level Scope the CLI delegates to: ONE agent (the `_paths` binding),
# built ONCE from the `_paths` constants. The daemon never uses this object — it
# builds a per-request Scope from ctx.paths (the AgentPathResolver result),
# because it serves many agents from one process (see context_reads.Scope).
_SCOPE = _engine.Scope(
    project_root=PROJECT_ROOT,
    world_dir=WORLD_DIR,
    agent_dir=AGENT_DIR,
    agent_name=AGENT_NAME,
    agent_write_roots=_write_roots(),
)


def normalize_path(file_path):
    """Resolve a file path to an absolute, normalized string.

    SEPARATOR NORMALIZATION MUST PRECEDE resolve() (g-240-105). Claude Code
    sends file_path in NATIVE form, so on Windows every path arrives
    backslashed. Resolving FIRST and replacing after is too late: on a POSIX
    Path implementation a backslashed string has no separators at all, so it
    parses as ONE relative filename component and resolve() glues CWD onto the
    front — yielding <cwd>/<whole-path> which matches no tracked prefix. The
    read is then dropped silently at rc=0, and the read-before-edit advisory
    it feeds inverts from never-firing to always-firing (a 100% false-positive
    banner, which read-before-edit.md Rule 4 calls worse than a silent one).
    The trailing replace is still required for WindowsPath's backslash output.
    """
    return _engine.normalize_path(file_path)


def is_in_scope(normalized):
    """Check if a normalized path falls within tracked prefixes or is a tracked file.

    This is the NARROW scope — used by the BLOCKING re-read dedup gate
    (cmd_gate). Widening it would start blocking whole-file re-reads of the
    added prefix; see ADVISORY_EXTRA_PREFIXES for why core/scripts must NOT be
    dedup-blocked. The advisory uses is_in_scope_advisory (wider) and the
    recorder is_in_scope_record (widest) instead.
    """
    return _engine.is_in_scope(_SCOPE, normalized)


def is_in_scope_advisory(normalized):
    """WIDER scope for the read-before-edit ADVISORY (cmd_check_file), and the
    in-repo half of the recorder's scope (cmd_record calls is_in_scope_record, a
    superset). Superset of is_in_scope: adds ADVISORY_EXTRA_PREFIXES
    (core/scripts) so the advisory fires on framework-CODE edits. The BLOCKING
    dedup gate (cmd_gate) deliberately does NOT call this — see the
    ADVISORY_EXTRA_PREFIXES comment (g-115-2210) for the re-read-block rationale.
    """
    return _engine.is_in_scope_advisory(_SCOPE, normalized)


def is_in_scope_record(normalized):
    """WIDEST scope, for the RECORDER (cmd_record) ONLY ().

    Adds PRODUCT-REPO reads to is_in_scope_advisory: a file under an
    AGENT_WRITE_PATH root that lies outside BOTH this repo and the world. The
    Q4 provenance sampler asks this tracker "did the session fetch the source
    it cites?", and before this tier a product file opened with the Read tool
    was never recorded — so an accurate product-repo citation scored
    `decorative-citation`, the same verdict as a file never opened, and the
    only move that cleared it was deleting the citation.

    Recorder only. cmd_gate keeps is_in_scope (a product file is never
    dedup-blocked) and cmd_check_file keeps is_in_scope_advisory (the pre-edit
    advisory stays silent on product code, which is what
    pre-edit-context-gate.sh documents).

    PROJECT_ROOT and WORLD_DIR are excluded even when a write root contains
    them, so the in-repo and world classes are decided by the lists above on
    every box, whatever its write roots span. q4_provenance_sample's
    expressible_predicate resolves tokens only under those two roots, where
    this tier is therefore empty. Widen this tier into either root and that
    predicate must switch to this function in the same change.

    g-378-18393: the engine's is_in_scope_record also credits the agent's OWN
    agents/<agent>/temp/** tree (where a worker clones a product repo to review
    a PR) — recorder-only, same posture as the product tier. The engine is the
    single source of truth; this CLI predicate delegates to it.
    """
    return _engine.is_in_scope_record(_SCOPE, normalized)


def _read_raw_lines(session_id=None):
    """Read tracker file, return (session_id_or_None, [path_lines])."""
    return _engine._read_raw_lines(_SCOPE, session_id)


def _read_tracker_split(session_id=None):
    """Read the tracker file, return (full_paths, partial_paths) as two sets.

    Side effect: if session_id doesn't match stored session, DELETES the tracker
    file and returns empty. Since g-115-11179 this fires only on the agent-wide
    singleton (a per-session tracker's header always names its own session), and
    there it is still the ONLY mechanism that clears a previous session's
    entries — do not remove it.
    """
    return _engine.read_tracker_split(_SCOPE, session_id)


def read_tracker(session_id=None):
    """Set of FULLY-read paths. Ranged reads are deliberately EXCLUDED.

    Every pre-g-115-3747 caller keeps its exact original semantics, which is what
    stops cmd_gate from ever refusing a whole-file read on the strength of a
    ranged peek. Advisory consumers want _read_tracker_split() instead, which
    hands back both sets so they can tell "never opened" from "opened in part".
    """
    return _engine.read_tracker(_SCOPE, session_id)


def append_tracker(normalized, session_id=None, partial=False):
    """Append a single path to the tracker file.

    partial=True writes the entry behind PARTIAL_PREFIX so it is visible to the
    advisory but invisible to the blocking dedup gate.
    """
    _engine.append_tracker(_SCOPE, normalized, session_id, partial=partial)


def append_provenance(kind, value, session_id=None, when=None):
    """Record one non-file retrieval (url / search / node / board) this session."""
    _engine.append_provenance(_SCOPE, kind, value, session_id=session_id, when=when)


def read_provenance(session_id=None):
    """All provenance entries this session as [(kind, timestamp, value)].

    Shares _read_raw_lines with the path lanes, but deliberately does NOT go
    through _read_tracker_split — that function's job is to drop these.
    """
    return _engine.read_provenance(_SCOPE, session_id)


def remove_from_tracker(normalized, session_id=None):
    """Remove a path from the tracker file if present."""
    _engine.remove_from_tracker(_SCOPE, normalized, session_id)


def count_deliberate_retrievals(session_id=None):
    """How many DELIBERATE store/source consultations happened this session.

    Excludes `retrieval-auto` by construction — see DELIBERATE_RETRIEVAL_KINDS.
    """
    return _engine.count_deliberate_retrievals(_SCOPE, session_id)


def pulse_state_path(session_id=None):
    """Counter state for the zero-retrieval pulse, beside this session's tracker.

    Routed through tracker_path() rather than resolving a second time of its
    own: two concurrent sessions must not share a streak counter, for exactly
    the reason they must not share a dedup tracker (per-session routing,
    g-115-11179).
    """
    t = tracker_path(session_id=session_id)
    if t is None:
        return None
    return t.with_name(t.stem + "-pulse.txt")


# ---------------------------------------------------------------------------
# Subcommand wrappers — print the engine's captured streams, exit with its code
# ---------------------------------------------------------------------------

def _run(fn, *args, **kwargs):
    """Run an engine run_*(scope, ...) and replay its (rc, out, err) on this
    process's streams. The engine never prints or exits; this is the single
    place a result becomes stdout/stderr + SystemExit."""
    rc, out, err = fn(*args, **kwargs)
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    sys.exit(rc)


def cmd_gate(args):
    """PreToolUse gate: exit 0 to allow, exit 2 to block with message."""
    _run(_engine.run_gate, _SCOPE, args.file_path, session_id=args.session_id)


def cmd_record(args):
    """PostToolUse recorder: append path to tracker if in scope."""
    _run(_engine.run_record, _SCOPE, args.file_path, session_id=args.session_id,
         partial=bool(getattr(args, "partial", False)))


def cmd_invalidate(args):
    """PostToolUse invalidator: remove path from tracker if present.

    getattr rather than args.session_id: callers that build a Namespace
    directly (tests, and any in-process caller) predate the flag, and an
    AttributeError inside a PostToolUse hook is swallowed — it would silently
    disable invalidation entirely, which is a worse failure than the one it
    guards against (the full session-routing rationale is in the engine's
    run_invalidate).
    """
    _run(_engine.run_invalidate, _SCOPE, args.file_path,
         session_id=getattr(args, "session_id", None),
         keep_if_stamped=bool(getattr(args, "keep_if_stamped", False)))


def cmd_check(args):
    """Batch check: print convention file paths NOT yet in tracker."""
    _run(_engine.run_check, _SCOPE, args.names, session_id=args.session_id)


def cmd_check_file(args):
    """Check if file paths are tracked. Print untracked ones (in scope only).

    The default-output contract (bare path per line; a partial counts as not
    in context) is what the FIVE digest-loader callers rely on; only
    pre-edit-context-gate.sh passes --partial-aware. Full rationale in the
    engine's run_check_file docstring.
    """
    _run(_engine.run_check_file, _SCOPE, args.file_paths,
         session_id=args.session_id,
         partial_aware=bool(getattr(args, "partial_aware", False)),
         stamp=bool(getattr(args, "stamp", False)))


def cmd_clear(args):
    """Delete the tracker file THIS session uses (session-aware since
    g-115-7188 — rationale in the engine's run_clear)."""
    _run(_engine.run_clear, _SCOPE,
         session_id=getattr(args, "session_id", None))


def cmd_status(args):
    """Print tracker contents for debugging — this session's tracker."""
    _run(_engine.run_status, _SCOPE,
         session_id=getattr(args, "session_id", None))


def cmd_record_prov(args):
    """PostToolUse: record one non-file retrieval into the session manifest."""
    _run(_engine.run_record_prov, _SCOPE, args.kind, args.value,
         session_id=args.session_id)


def cmd_retrieval_floor(args):
    """exit 0 = this session HAS consulted something; exit 1 = zero.

    THE NEGATIVE IS NARROW AND MUST BE READ AS SUCH (guard-4407) — see the
    engine's run_retrieval_floor docstring; every consumer is ADVISORY.
    """
    _run(_engine.run_retrieval_floor, _SCOPE, session_id=args.session_id,
         quiet=bool(getattr(args, "quiet", False)))


def cmd_retrieval_pulse(args):
    """exit 0 = pulse FIRED (advisory printed); exit 1 = silent.

    The exit code IS the answer (the original sys.exit, not a return, because
    a return would be discarded by the dispatcher) — see the engine's
    run_retrieval_pulse docstring for the REUSE count_deliberate_retrievals
    constraint (g-357-47 layer 2).
    """
    _run(_engine.run_retrieval_pulse, _SCOPE, session_id=args.session_id,
         threshold=getattr(args, "threshold", None),
         quiet=bool(getattr(args, "quiet", False)))


def cmd_provenance_check(args):
    """Answer 'was this retrieved this session?' for each query — exit 0 only when all were."""
    _run(_engine.run_provenance_checks, _SCOPE, args.query,
         session_id=args.session_id,
         quiet=bool(getattr(args, "quiet", False)))


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description="Context read deduplication engine")
    sub = parser.add_subparsers(dest="command", required=True)

    gate_p = sub.add_parser("gate", help="PreToolUse gate: allow or block re-reads")
    gate_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    gate_p.add_argument("file_path", help="Absolute path to the file being read")

    record_p = sub.add_parser("record", help="Record a file read into the tracker")
    record_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    record_p.add_argument("--partial", action="store_true",
                          help="Ranged read (offset/limit/pages) — advisory-visible, never dedup-blocking")
    record_p.add_argument("file_path", help="Absolute path to the file that was read")

    inv_p = sub.add_parser("invalidate", help="Remove a file from the tracker (modified)")
    inv_p.add_argument("file_path", help="Absolute path to the file that was modified")
    inv_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    inv_p.add_argument("--keep-if-stamped", action="store_true",
                       help="Keep the entry while the file is the copy check-file --stamp handed")

    check_p = sub.add_parser("check", help="Batch check: print untracked convention paths")
    check_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    check_p.add_argument("names", nargs="+", help="Convention names (e.g., aspirations pipeline)")

    cf_p = sub.add_parser("check-file", help="Check if file paths are tracked (print untracked)")
    cf_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    cf_p.add_argument("--partial-aware", action="store_true",
                      help="Prefix ranged-read-only paths with 'PARTIAL\\t' (edit advisory only)")
    cf_p.add_argument("--stamp", action="store_true",
                      help="Record each printed file as handed (for invalidate --keep-if-stamped)")
    cf_p.add_argument("file_paths", nargs="+", help="Absolute file paths to check")

    clear_p = sub.add_parser("clear", help="Delete the tracker file")
    clear_p.add_argument("--session-id", default=None,
                         help="Session ID (from hook JSON; default $MIND_SID) — clears THAT "
                              "session's tracker. With neither, the agent-wide tracker.")
    status_p = sub.add_parser("status", help="Print tracker contents")
    status_p.add_argument("--session-id", default=None, help="Current session ID (default $MIND_SID)")

    rp_p = sub.add_parser("record-prov", help="Record a non-file retrieval (URL, node, board msg)")
    rp_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    rp_p.add_argument("--kind", default="url", choices=list(PROVENANCE_KINDS),
                      help="What kind of thing was retrieved (default: url)")
    rp_p.add_argument("value", help="The URL, node key, or message id that was retrieved")

    rf_p = sub.add_parser("retrieval-floor",
                          help="Count DELIBERATE consultations this session; exit 1 if zero")
    rf_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    rf_p.add_argument("--quiet", action="store_true", help="Exit code only, no count")

    pu_p = sub.add_parser("retrieval-pulse",
                          help="Tick the zero-retrieval counter; exit 0 (+advisory) when it fires")
    pu_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    pu_p.add_argument("--threshold", type=int, default=None,
                      help="Consecutive no-consultation tool calls before firing "
                           "(default: $RETRIEVAL_PULSE_THRESHOLD or %d; <=0 disables)"
                           % DEFAULT_PULSE_THRESHOLD)
    pu_p.add_argument("--quiet", action="store_true", help="Exit code only, no advisory text")

    pc_p = sub.add_parser("provenance-check",
                          help="Was each URL/path/node retrieved this session? exit 0 all, 1 not")
    pc_p.add_argument("--session-id", default=None, help="Current session ID (from hook JSON)")
    pc_p.add_argument("--quiet", action="store_true", help="Exit code only, no output")
    pc_p.add_argument("query", nargs="+", help="URL, file path, or tree-node key (one verdict line each)")

    return parser


DISPATCH = {
    "gate": cmd_gate,
    "record": cmd_record,
    "invalidate": cmd_invalidate,
    "check": cmd_check,
    "check-file": cmd_check_file,
    "clear": cmd_clear,
    "status": cmd_status,
    "record-prov": cmd_record_prov,
    "retrieval-floor": cmd_retrieval_floor,
    "retrieval-pulse": cmd_retrieval_pulse,
    "provenance-check": cmd_provenance_check,
}


def _keep_scope(session_id):
    """Leave the memo the hook dispatcher's answerer reads (_context_reads_fast.py, ): the scope this start built for
    this session, and what it saw at every place that scope was worked out from. Called only for a start the dispatcher made with
    nothing in its own environment naming an agent or a path, and kept only where this session has one binding and it is to the
    agent this start ran as. A memo under a minute old is left as it is; an older one is what keep() holds this start against
    before the answerer is served from it. Never raises: a memo that is not there costs one more start of this script, nothing
    else."""
    try:
        import _context_reads_fast as fast

        if fast.young(str(PROJECT_ROOT), session_id):
            return
        root, me = agents_root(), Path(__file__).resolve()
        folders = sorted(entry for entry in root.iterdir() if entry.is_dir())
        bindings = [agent_session_dir(folder.name, session_id) / "binding.yaml" for folder in folders]
        if [folder.name for folder, binding in zip(folders, bindings) if binding.is_file()] != [AGENT_NAME]:
            return
        session_dir = agent_session_dir(AGENT_NAME, session_id)
        # Every place the scope was worked out from: the folders and files it was read from, and the code that read them (each
        # module this start loaded from the scripts folder, and the shell files its launcher goes through).
        here = {os.path.normcase(os.path.abspath(folder)) for folder in (str(me.parent), os.path.dirname(__file__) or ".")}
        loaded = sorted({os.path.abspath(module.__file__) for module in list(sys.modules.values())
                         if getattr(module, "__file__", None)
                         and os.path.normcase(os.path.dirname(os.path.abspath(module.__file__))) in here})
        watch = [root, MIND_DATA_DIR, MIND_DATA_DIR / ".env.local", me] + loaded
        watch += [me.parent / name for name in ("_paths.sh", "_platform.sh", "_python_launcher.sh", "session-binding-read.sh",
                                                "_session_binding.py", "context-reads-gate.sh", "context-reads-record.sh")]
        watch += [folder / "local-paths.conf" for folder in folders] + bindings
        fast.keep(str(PROJECT_ROOT), session_id,
                  {"project_root": str(_SCOPE.project_root), "world_dir": str(_SCOPE.world_dir) if _SCOPE.world_dir else None,
                   "agent_dir": str(_SCOPE.agent_dir), "agent_name": _SCOPE.agent_name,
                   "agent_write_roots": [str(root_) for root_ in _SCOPE.agent_write_roots]},
                  str(session_dir), [str(place) for place in watch])
    except Exception:
        pass


def main():
    parser = build_parser()
    args = parser.parse_args()
    # : an omitted --session-id falls back to MIND_SID, which
    # bash-agent-inject.py puts on every Bash-tool command. Resolved once, here,
    # so every subcommand agrees; a hook's explicit flag still wins. Without it
    # the flagless callers (load-conventions.sh, the digest loaders) would read
    # the agent-wide file while the session's hooks write its own ().
    if hasattr(args, "session_id") and not args.session_id:
        args.session_id = os.environ.get("MIND_SID") or None
    fn = DISPATCH.get(args.command)
    if fn is None:
        parser.error(f"Unknown command: {args.command}")
    if args.command in ("gate", "record") and os.environ.get("HOOK_PATHS_FROM_FILES") == "1":
        _keep_scope(args.session_id)
    fn(args)


if __name__ == "__main__":
    # Fail-open: if anything goes wrong, allow the read (exit 0)
    try:
        main()
    except SystemExit:
        raise  # sys.exit(2) in gate MUST propagate — removing this breaks all dedup
    except Exception:
        sys.exit(0)
