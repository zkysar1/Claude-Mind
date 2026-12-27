"""Importable context-read engine ( u21 — the context-reads family twin).

The 992-line CLI `context-reads.py` delegates every subcommand to THIS module.
This module is importable: it has NO import-time side effects. The CLI's
import-time work (the 10 s self-destruct timer, the `_paths` agent binding, the
stdout/stderr reconfigure) stays in the CLI, because it belongs to a
short-lived hook subprocess, not to a long-lived daemon that serves many agents
from one process.

Why a Scope
-----------
The CLI bakes its path context into module-level constants at import time
(`_paths.PROJECT_ROOT`, `_paths.WORLD_DIR`, `_paths.AGENT_DIR`, ...). A daemon
cannot do that: it serves many agents, so the path context must arrive per
request (`ctx.paths`, the AgentPathResolver result — `mind_api/src/agent_paths.py`
exists for exactly this reason). `Scope` is the per-call path context. Every
function below takes a `Scope` as its first argument; none reads module state.

The CLI keeps a single module-level `_SCOPE` built from the `_paths` constants
at import time and re-exposes every attribute this module's consumers already
import (TRACKED_PREFIXES, TRACKED_FILES, ADVISORY_EXTRA_PREFIXES,
normalize_path, is_in_scope, is_in_scope_advisory, read_tracker,
read_provenance, ...). Those attributes are ALIASES of the module-level
_Scope's derived state, so a test that reads `cr.TRACKED_PREFIXES` (the fast-
path scope test) and a function call see the same lists.

Results, not exits
------------------
Every `run_*` returns `(exit_code, stdout, stderr)` and never calls sys.exit,
print or os._exit. The daemon maps that straight onto its
`{"ok": true, "decision", "exit_code", "stdout", "stderr"}` answer
(`mind_api/src/endpoints/hooks_eval.py`). The CLI's `cmd_*` wrappers print the
captured streams and `sys.exit(rc)` — `sys.exit(2)` from the gate MUST still
propagate, so the CLI's `__main__` re-raises SystemExit exactly as before.

Byte-for-byte behaviour
-----------------------
The engine's logic is a line-for-line transplant of the CLI's cmd_* bodies:
the same order of operations (the tracker read that clears a stale cross-
session entry MUST run before the scope test in gate and record), the same
message text, the same relpath fallbacks, the same fail-open returns. The
differential tests pin it against the pre-refactor CLI over a staged world.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

# The annotations in this file are never evaluated (the __future__ import above), so the names they use are imported for a
# type checker only. Every context-reads child imports this module, two of them on each Read, and `dataclasses` (which
# imports `inspect`) and `typing` were most of what that import cost (). Scope below is therefore a plain class.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import List, Optional, Sequence, Set, Tuple

# Result shape: (exit_code, stdout, stderr). Matches hooks_eval.py's
# `Result = Tuple[int, str, str]` and its `PASS = (0, "", "")`.
Result = tuple
PASS: Result = (0, "", "")

SESSION_HEADER_PREFIX = "#session:"

# Marker for a RANGED read (offset/limit/pages). The full/partial split and why
# partials stay OUT of read_tracker() are documented in the CLI's
# PARTIAL_PREFIX block () — this constant carries that contract.
PARTIAL_PREFIX = "#partial:"

# Marker for a PROVENANCE entry — a thing RETRIEVED this session that is not a
# local file read (). Contract in the CLI's PROVENANCE_PREFIX block.
PROVENANCE_PREFIX = "#prov:"

PROVENANCE_KINDS = ("url", "search", "node", "board", "retrieval", "retrieval-auto", "repo")

# Kinds that count as the agent having actually consulted something.
# `retrieval-auto` is excluded by construction (guard-1760). So is `repo`, a whole git or gh
# read of a code-hosting source (): it lets a Q4 citation pass, and it is not a
# consultation of the stores the retrieval pulse asks about.
DELIBERATE_RETRIEVAL_KINDS = ("url", "search", "node", "board", "retrieval")

DEFAULT_PULSE_THRESHOLD = 15

PULSE_ADVISORY = (
    "[retrieval-pulse] ADVISORY: {n} substantive tool calls this session with no new "
    "recorded store consultation. If you are about to edit an existing file (point 10), "
    "file a goal that prescribes a fix (11), run a probe whose empty result authorizes an "
    "action (12), report a count or census (13), or declare something absent/impossible (8) "
    "— retrieve first: bash core/scripts/retrieve.sh --category \"<topic>\" --depth shallow. "
    "Consultations made with cat/curl/grep are invisible to the manifest (guard-4407), so "
    "this is a prompt to check, never a claim that you have retrieved nothing."
)


# ---------------------------------------------------------------------------
# Scope — the per-call path context
# ---------------------------------------------------------------------------

class Scope:
    """The path context one context-reads call runs against.

    Built ONCE per agent identity:

    * CLI: a module-level Scope from the `_paths` constants, at import time.
      The CLI process IS one agent (the `_paths` binding), so import-time is
      exactly the CLI's existing posture.
    * daemon: per request, from `ctx.paths` (the AgentPathResolver result for
      the X-Mind-Agent header). NEVER from `_paths` module constants — the
      daemon serves many agents from one process and `_paths` binds one.

    `sessions_root` is `agent_dir / "sessions"`; the CLI's `tracker_path`
    resolves per-session dirs through `_paths.agent_session_dir`, which is
    exactly `agents/<name>/sessions/<sid>` (the Phase 2.6 layout). The daemon's
    `ctx.paths.session_dir(sid)` composes the same dir from the same layout
    constant (agent_paths.SESSIONS_DIRNAME). One dir, two resolvers.

    `agent_write_roots` are the ABSOLUTE, forward-slash-normalized roots of
    the agent's AGENT_WRITE_PATH conf entries (g-115-9674, the recorder's
    product-repo tier). The CLI computes them at import from
    `_paths.read_agent_conf()`; the daemon parses the request agent's
    local-paths.conf with `_path_roots.read_paths_conf`. They are frozen per
    Scope because the conf is written once at /start and never changes for
    the agent's life (the same assumption agent_paths.py's resolver cache
    makes); the CLI re-read the same unchanged conf per call before this split,
    so freezing is behaviour-identical.
    """

    # A plain class with the constructor, the equality and the repr the dataclass gave it (see the note at the imports).
    # _FIELDS is every attribute in the order the dataclass declared them: the five arguments, then the derived state.
    _FIELDS = ("project_root", "world_dir", "agent_dir", "agent_name", "agent_write_roots",
               "config_dir", "conventions_dir", "domain_conventions_dir", "session_dir", "sessions_root",
               "tracked_prefixes", "tracked_files", "advisory_extra_prefixes", "identity_files")

    def __init__(self, project_root: Path, world_dir: Optional[Path] = None, agent_dir: Optional[Path] = None,
                 agent_name: Optional[str] = None, agent_write_roots: Tuple[str, ...] = ()) -> None:
        self.project_root = project_root
        self.world_dir = world_dir
        self.agent_dir = agent_dir
        self.agent_name = agent_name
        self.agent_write_roots = agent_write_roots

        # --- derived state (computed once; the CLI aliases these) ---

        self.config_dir = self.project_root / "core" / "config"
        self.conventions_dir = self.config_dir / "conventions"
        self.domain_conventions_dir = (
            self.world_dir / "conventions" if self.world_dir else None
        )
        self.session_dir = self.agent_dir / "session" if self.agent_dir else None
        self.sessions_root = self.agent_dir / "sessions" if self.agent_dir else None

        self.tracked_prefixes = [
            str(self.config_dir),
            str(self.project_root / ".claude" / "skills"),
        ]
        # WORLD_DIR is None on UNINITIALIZED first-run (no local-paths.conf
        # yet); guard so /start can run load-conventions without crashing
        # before Phase B writes the conf. Mirrors the CLI's original guard.
        if self.world_dir:
            self.tracked_prefixes.extend([
                str(self.world_dir / "knowledge" / "tree"),
                str(self.world_dir / "conventions"),
            ])

        # BOTH compact files must be listed ( — the omission bug the
        # CLI's TRACKED_FILES block documents).
        self.tracked_files = (
            [
                str(self.agent_dir / "session" / "aspirations-compact.json"),
                str(self.agent_dir / "session" / "aspirations-compact-summary.json"),
            ]
            if self.agent_dir
            else []
        )

        # Advisory-ONLY extension (): the BLOCKING gate must NOT
        # dedup-block core/scripts re-reads.
        self.advisory_extra_prefixes = [
            str(self.project_root / "core" / "scripts"),
        ]

        # The identity files orchestrator Phase -0.5d restores (load-identity.py).
        # RECORDER scope only, like the product and temp tiers: the loader asks
        # whether a whole Read of each is still in context. Never the blocking
        # gate (a deliberate whole re-read of self.md must pass, rules/self.md)
        # and never the pre-edit advisory (silent on agents/<agent>/**).
        self.identity_files = [
            str(p) for p in (
                self.agent_dir / "self.md" if self.agent_dir else None,
                self.world_dir / "program.md" if self.world_dir else None,
            ) if p is not None
        ]

    def __repr__(self) -> str:
        return "%s(%s)" % (self.__class__.__qualname__, ", ".join("%s=%r" % (k, getattr(self, k)) for k in self._FIELDS))

    def __eq__(self, other):
        if other.__class__ is not self.__class__:
            return NotImplemented
        return all(getattr(self, k) == getattr(other, k) for k in self._FIELDS)

    @property
    def tree_prefix(self) -> Optional[str]:
        """<world>/knowledge/tree as a normalized prefix, or None (no world)."""
        if not self.world_dir:
            return None
        return str(self.world_dir / "knowledge" / "tree").replace("\\", "/")

    @classmethod
    def from_paths(cls, *, project_root: Path, world: Optional[Path] = None,
                   meta: Optional[Path] = None, agent: Optional[Path] = None,
                   agent_name: Optional[str] = None,
                   agent_write_roots: Sequence[str] = ()) -> "Scope":
        """Build a Scope from an AgentPaths-shaped triple (the daemon seam).

        `agent_write_roots` is the caller's parsed AGENT_WRITE_PATH value —
        the daemon parses the request agent's local-paths.conf with
        `_path_roots.read_paths_conf`; the CLI never uses this constructor.
        """
        return cls(
            project_root=Path(project_root),
            world_dir=Path(world) if world else None,
            agent_dir=Path(agent) if agent else None,
            agent_name=agent_name,
            agent_write_roots=tuple(agent_write_roots),
        )


# ---------------------------------------------------------------------------
# Path normalization and scope predicates
# ---------------------------------------------------------------------------

def normalize_path(file_path) -> str:
    """Resolve a file path to an absolute, normalized string.

    SEPARATOR NORMALIZATION MUST PRECEDE resolve() (g-240-105) — the full
    rationale (Windows backslash forms, POSIX mis-resolve, the 100%
    false-positive advisory inversion) is in the CLI's docstring; this is the
    one true definition both tiers share.
    """
    p = Path(str(file_path).replace("\\", "/")).resolve()
    # Forward slashes are the canonical form — all tracker lookups depend on this
    return str(p).replace("\\", "/")


def is_in_scope(scope: Scope, normalized: str) -> bool:
    """NARROW scope — the BLOCKING re-read dedup gate (run_gate).

    Widening it starts blocking whole-file re-reads of the added prefix; see
    the ADVISORY_EXTRA_PREFIXES comment in Scope for why core/scripts must NOT
    be dedup-blocked.
    """
    for tf in scope.tracked_files:
        if normalized == tf.replace("\\", "/"):
            return True
    for prefix in scope.tracked_prefixes:
        norm_prefix = prefix.replace("\\", "/")
        if normalized.startswith(norm_prefix):
            return True
    return False


def is_in_scope_advisory(scope: Scope, normalized: str) -> bool:
    """WIDER scope for the read-before-edit ADVISORY (run_check_file) and the
    in-repo half of the recorder's scope. Superset of is_in_scope: adds
    ADVISORY_EXTRA_PREFIXES (core/scripts) so the advisory fires on
    framework-CODE edits.
    """
    if is_in_scope(scope, normalized):
        return True
    for prefix in scope.advisory_extra_prefixes:
        if normalized.startswith(prefix.replace("\\", "/")):
            return True
    return False


def is_in_scope_record(scope: Scope, normalized: str) -> bool:
    """WIDEST scope, for the RECORDER (run_record) ONLY ().

    Adds PRODUCT-REPO reads to is_in_scope_advisory: a file under an
    AGENT_WRITE_PATH root that lies outside BOTH this repo and the world.
    PROJECT_ROOT and WORLD_DIR are excluded even when a write root contains
    them. Fail-open on any resolution problem (today's behaviour: not
    recorded), mirroring the CLI's bare except.

    g-378-18393: also adds the agent's OWN private temp/ tree (agents/<agent>/
    temp/**), where a worker clones a product repo into a scratch directory to
    review a PR. Such a clone is NOT under an AGENT_WRITE_PATH root, so it fell
    through the product tier and a WHOLE Read of it was never recorded — leaving
    Q4 to grade an honest path:line cite `decorative-citation`, the same verdict
    as a file never opened (the g-115-9674 defect, one tier wider). This mirrors
    the product tier: recorder-only, whole-vs-partial carried by run_record, and
    the blocking dedup gate (is_in_scope) and the pre-edit advisory
    (is_in_scope_advisory) both stay narrow so a scratch read is never
    dedup-blocked and the advisory stays silent on it. The tree is the agent's
    OWN private staging area (git-ignored, per-agent), so no cross-agent read is
    credited; a scratch clone OUTSIDE this tree (e.g. a plain /tmp clone) stays
    unrecorded, as before.

    Also the two identity files (Scope.identity_files), so load-identity.py can
    tell a whole Read of self.md or program.md that is still in context.
    """
    if is_in_scope_advisory(scope, normalized):
        return True
    try:
        if any(normalized == normalize_path(p) for p in scope.identity_files):
            return True
        from _path_roots import is_under
        if scope.agent_dir is not None:
            agent_temp = normalize_path(scope.agent_dir / "temp")
            if is_under(normalized, agent_temp):
                return True
        if any(is_under(normalized, normalize_path(g))
               for g in (scope.project_root, scope.world_dir) if g):
            return False
        return any(is_under(normalized, normalize_path(root))
                   for root in scope.agent_write_roots)
    except Exception:
        return False  # today's behaviour: not recorded


# ---------------------------------------------------------------------------
# Tracker file I/O (append-cheap by contract — guard-875)
# ---------------------------------------------------------------------------

def tracker_path(scope: Scope, session_id=None) -> Optional[Path]:
    """Effective context-reads tracker path: one tracker per SESSION ().

    Any session whose per-session dir exists gets sessions/<sid>/
    body-context-reads.txt; only a caller with no session id, or a session
    with no per-session dir, uses the agent-wide session/context-reads.txt.
    The full routing rationale is in the CLI's tracker_path docstring.
    """
    if scope.session_dir is None:
        return None
    if session_id and scope.sessions_root is not None:
        body_dir = scope.sessions_root / session_id
        if body_dir.is_dir():
            return body_dir / "body-context-reads.txt"
    return scope.session_dir / "context-reads.txt"


def identity_stamps_path(tracker: Path) -> Path:
    """Where load-identity.py keeps the hashes of what it last printed, beside its tracker."""
    return tracker.with_name(tracker.stem + "-identity.json")


def _read_raw_lines(scope: Scope, session_id=None):
    """Read tracker file, return (session_id_or_None, [path_lines])."""
    tp = tracker_path(scope, session_id)
    if tp is None or not tp.exists():
        return None, []
    lines = tp.read_text(encoding="utf-8").strip().splitlines()
    if not lines:
        return None, []
    stored_sid = None
    path_lines = lines
    if lines[0].startswith(SESSION_HEADER_PREFIX):
        stored_sid = lines[0][len(SESSION_HEADER_PREFIX):]
        path_lines = lines[1:]
    return stored_sid, path_lines


def peek_tracker(scope: Scope, session_id=None):
    """(the session the tracker's header names, full paths, partial paths): read_tracker_split without its side effect.

    A tracker that names another session is reported, not deleted. For a reader that must leave the file as it found it:
    the hook dispatcher, comparing what a recorder child left with what its own answer would have left (g-378-18700).
    """
    stored_sid, path_lines = _read_raw_lines(scope, session_id)
    full, partial = set(), set()
    for line in path_lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith(PROVENANCE_PREFIX):
            continue  # provenance markers are not path reads
        if line.startswith(PARTIAL_PREFIX):
            partial.add(line[len(PARTIAL_PREFIX):])
        else:
            full.add(line)
    return stored_sid, full, partial


def read_tracker_split(scope: Scope, session_id=None) -> Tuple[Set[str], Set[str]]:
    """Read the tracker file, return (full_paths, partial_paths) as two sets.

    Side effect: if session_id doesn't match stored session, DELETES the
    tracker file and returns empty. Since g-115-11179 this fires only on the
    agent-wide singleton (a per-session tracker's header always names its own
    session), and there it is still the ONLY mechanism that clears a previous
    session's entries — do not remove it.
    """
    stored_sid, full, partial = peek_tracker(scope, session_id)

    if session_id and stored_sid and session_id != stored_sid:
        tp = tracker_path(scope, session_id)
        if tp is not None and tp.exists():
            tp.unlink()
        return set(), set()
    return full, partial


def read_tracker(scope: Scope, session_id=None) -> Set[str]:
    """Set of FULLY-read paths. Ranged reads are deliberately EXCLUDED.

    Every pre-g-115-3747 caller keeps its exact original semantics, which is
    what stops run_gate from ever refusing a whole-file read on the strength
    of a ranged peek. Advisory consumers want read_tracker_split() instead.
    """
    return read_tracker_split(scope, session_id)[0]


TRACKER_LOCK_WAIT_S = 0.5      # how long a writer waits for the one before it, and then goes ahead without the lock
_TRACKER_LOCK_AT = 0x7FFFFFF0  # the byte a Windows writer holds: far past the end of any tracker, so no read or write of the text meets it


class _TrackerWriter:
    """One writer at a time on one tracker file, across processes (, rb-101380).

    Every Read starts its own recorder process, and a message of parallel Reads starts them together. Two that both found no
    tracker each wrote a whole new one, and a writer dropping a stale entry wrote back only the lines IT had read: either way
    another process's entry was gone. Writers now take turns. The lock is on the tracker file itself, so there is no second
    file to list or clean up: one byte far past its end on Windows, where a lock covers a range of bytes and other handles
    cannot touch that range, and flock elsewhere. A reader takes no lock: no writer here empties the file on the way or
    leaves a piece of a line in it. A writer that waits keeps the file closed, because Windows removes no file that is open.
    A lock another writer keeps past TRACKER_LOCK_WAIT_S is done without (a holder keeps it for milliseconds, and one record
    can wait twice inside its hook's five seconds), and at once one the file system does not offer: a hook must never hang,
    and without the lock a writer is where every writer was before. (_fileops has locks, and importing it costs more than
    the whole record.)
    """

    def __init__(self, tp) -> None:
        self.tp, self.fd, self.held = tp, None, False

    def _lock(self, take: bool) -> None:
        if os.name == "nt":
            import msvcrt
            os.lseek(self.fd, _TRACKER_LOCK_AT, os.SEEK_SET)
            msvcrt.locking(self.fd, msvcrt.LK_NBLCK if take else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.fd, (fcntl.LOCK_EX | fcntl.LOCK_NB) if take else fcntl.LOCK_UN)

    def _close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def __enter__(self):
        import time
        give_up = time.monotonic() + TRACKER_LOCK_WAIT_S
        try:
            while True:
                self.fd = os.open(str(self.tp), os.O_RDWR | os.O_CREAT, 0o666)
                try:
                    self._lock(True)
                    self.held = True
                    break
                except (BlockingIOError, PermissionError):      # another writer holds it
                    self._close()                               # not kept open while waiting
                if time.monotonic() >= give_up:
                    break
                time.sleep(0.003)
        except OSError:
            self._close()
        return self

    def __exit__(self, *exc) -> bool:
        try:
            if self.held:
                self._lock(False)
        except OSError:
            pass
        self._close()
        return False


def _append_line(tp: Path, entry: str, session_id) -> None:
    """Append one already-composed line, with the session header before it on a tracker that holds nothing yet.

    APPEND-CHEAP BY CONTRACT (guard-875): one open(..., "a") + one write, never a read of the whole file. Never an open
    for writing from the start either: that empties the file first, and a recorder starting at that moment lost its entry.
    """
    with _TrackerWriter(tp):
        with open(tp, "a", encoding="utf-8") as f:
            header = f"{SESSION_HEADER_PREFIX}{session_id}\n" if session_id and os.fstat(f.fileno()).st_size == 0 else ""
            f.write(header + entry + "\n")



def append_tracker(scope: Scope, normalized: str, session_id=None,
                   partial: bool = False) -> None:
    """Append a single path to the tracker file.

    partial=True writes the entry behind PARTIAL_PREFIX so it is visible to
    the advisory but invisible to the blocking dedup gate.
    """
    if scope.session_dir is None:
        return  # No agent bound

    entry = (PARTIAL_PREFIX + normalized) if partial else normalized
    tp = tracker_path(scope, session_id)
    # The per-Body tracker lives under sessions/<unitKey>/ (created by /start
    # FORK-BODY); the agent-wide tracker under session/. Guard the parent dir
    # so a torn-down dir is a no-op rather than a crash.
    if tp is None or not tp.parent.is_dir():
        return

    _append_line(tp, entry, session_id)


def append_provenance(scope: Scope, kind, value, session_id=None, when=None) -> None:
    """Record one non-file retrieval (url / search / node / board) this session."""
    if scope.session_dir is None:
        return
    tp = tracker_path(scope, session_id)
    if tp is None or not tp.parent.is_dir():
        return
    ts = when or datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    # Newlines would forge extra entries; pipes are the field separator for the
    # first two fields only, so they are safe inside the value itself.
    value = str(value).replace("\r", " ").replace("\n", " ").strip()
    kind = str(kind).replace("|", "-").strip()
    if not value:
        return
    _append_line(tp, f"{PROVENANCE_PREFIX}{kind}|{ts}|{value}", session_id)


def read_provenance(scope: Scope, session_id=None) -> List[Tuple[str, str, str]]:
    """All provenance entries this session as [(kind, timestamp, value)].

    Shares _read_raw_lines with the path lanes, but deliberately does NOT go
    through read_tracker_split — that function's job is to drop these.
    """
    stored_sid, path_lines = _read_raw_lines(scope, session_id)
    if session_id and stored_sid and session_id != stored_sid:
        return []          # stale tracker; the split-reader owns deleting it
    out = []
    for line in path_lines:
        line = line.strip()
        if not line.startswith(PROVENANCE_PREFIX):
            continue
        body = line[len(PROVENANCE_PREFIX):]
        parts = body.split("|", 2)
        if len(parts) == 3:
            out.append((parts[0], parts[1], parts[2]))
    return out


def remove_from_tracker(scope: Scope, normalized: str, session_id=None) -> None:
    """Remove a path from the tracker file if present."""
    tp = tracker_path(scope, session_id)
    if tp is None or not tp.exists():
        return
    with _TrackerWriter(tp):
        lines = tp.read_text(encoding="utf-8").strip().splitlines()
        # Preserve session header, filter path lines
        header_lines = [l for l in lines if l.startswith(SESSION_HEADER_PREFIX)]
        path_lines = [l for l in lines if not l.startswith(SESSION_HEADER_PREFIX)]
        # BOTH forms must go. Clearing only the full entry would leave a partial one
        # behind, and the advisory would then stay silent for a file that has since
        # been modified — a false all-clear, which is the strictly worse direction
        # than the false alarm this whole change exists to remove.
        stale = (normalized, PARTIAL_PREFIX + normalized)
        remaining = [line for line in path_lines if line.strip() not in stale]
        if len(remaining) == len(path_lines):
            return  # Not found, nothing to do
        all_lines = header_lines + remaining
        content = ("\n".join(all_lines) + "\n") if all_lines else ""
        # Written over the whole of the old text in one piece and then cut off where the new text ends. The file is never empty
        # on the way and never holds a piece of a line: until the cut, a reader that takes no lock finds the new lines and then
        # empty ones, and a recorder starting now does not take the file for new. The bytes are those a text-mode write makes.
        data = content.replace("\n", os.linesep).encode("utf-8")
        with open(tp, "r+b") as f:
            f.write(data + b"\n" * (os.fstat(f.fileno()).st_size - len(data)))
            f.truncate(len(data))



def count_deliberate_retrievals(scope: Scope, session_id=None) -> int:
    """How many DELIBERATE store/source consultations happened this session.

    Excludes `retrieval-auto` by construction — see DELIBERATE_RETRIEVAL_KINDS
    and the CLI's g-357-47 block for why the split is load-bearing.
    """
    return sum(1 for kind, _ts, _v in read_provenance(scope, session_id=session_id)
               if kind in DELIBERATE_RETRIEVAL_KINDS)


def pulse_state_path(scope: Scope, session_id=None) -> Optional[Path]:
    """Counter state for the zero-retrieval pulse, beside this session's tracker."""
    t = tracker_path(scope, session_id)
    if t is None:
        return None
    return t.with_name(t.stem + "-pulse.txt")


def _read_pulse_state(path: Path) -> Tuple[int, int]:
    """(last_n, streak) from the one-line state file; (0, 0) on any problem."""
    try:
        parts = path.read_text(encoding="utf-8").split()
        return int(parts[0]), int(parts[1])
    except Exception:
        return 0, 0


def _write_pulse_state(path: Path, last_n: int, streak: int) -> None:
    """Best-effort atomic write. Never raises — this runs inside a hook path."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("%d %d\n" % (last_n, streak), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Handed stamps: which copy of a file this session was handed
# ---------------------------------------------------------------------------
# A loader that regenerates a cached file and finds the bytes unchanged (load-tree-summary.sh after a counter-only tree write)
# may keep the session's tracker entry only if the copy the model read is the file on disk now. Equal bytes alone do not show
# that: another agent on the box shares the file but has its own tracker, so its rewrite leaves this session's entry standing
# over a copy the model no longer matches. So `check-file --stamp` records, for each path it prints (the model then Reads it),
# the file's sha256 and inode, and `invalidate --keep-if-stamped` keeps the entry only while both still match. A rewrite by any
# writer that renames a new file into place changes the inode, even back to the same bytes. A stamp that is missing, unreadable
# or from another session never matches, so every doubt invalidates, which is what invalidate did before stamps.
#
# The gate reads the same stamps (). Record stamps the copy every whole Read hands over, for the paths the gate can
# refuse, and an entry whose file no longer has those bytes does not refuse the next Read: a script, a merge or another agent's
# write runs no invalidate hook, so the entry stood over a copy the model did not hold. Only the sha256 counts there, because the
# same bytes renamed into place are still the copy it holds. An entry with no stamp refuses, as before.

def stamp_path(scope: Scope, session_id=None) -> Optional[Path]:
    """Handed stamps, beside this session's tracker."""
    t = tracker_path(scope, session_id)
    if t is None:
        return None
    return t.with_name(t.stem + "-stamps.json")


def file_identity(path) -> Optional[dict]:
    """{"sha256", "ino"} of the file from one open handle; None if it cannot be read."""
    import hashlib  # here, not at the top: every Read hook imports this module
    try:
        with open(path, "rb") as f:
            data = f.read()
            ino = os.fstat(f.fileno()).st_ino
    except OSError:
        return None
    return {"sha256": hashlib.sha256(data).hexdigest(), "ino": ino}


def _read_stamps(path: Path, session_id=None) -> dict:
    """The stamps file's entries; {} when it is missing, unreadable or another session's."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("session") != (session_id or None):
        return {}
    files = data.get("files")
    return files if isinstance(files, dict) else {}


def record_stamps(scope: Scope, normalized_paths: Sequence[str], session_id=None) -> None:
    """Stamp each path as handed now. Never raises: a stamp that is not written costs one re-read."""
    sp = stamp_path(scope, session_id)
    if sp is None or not normalized_paths:
        return
    tmp = sp.with_name("%s.%d.tmp" % (sp.name, os.getpid()))
    try:
        import time
        sp.parent.mkdir(parents=True, exist_ok=True)
        with _TrackerWriter(tracker_path(scope, session_id)):     # parallel Reads stamp at the same moment
            files = _read_stamps(sp, session_id)
            for p in normalized_paths:
                ident = file_identity(p)
                if ident is None:
                    files.pop(p, None)
                else:
                    files[p] = ident
            tmp.write_text(json.dumps({"session": session_id or None, "files": files}, sort_keys=True), encoding="utf-8")
            for attempt in range(5):
                try:
                    os.replace(str(tmp), str(sp))
                    break
                except PermissionError:         # Windows replaces no file that a gate has open for reading
                    if attempt == 4:
                        raise
                    time.sleep(0.005)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass


def stamp_matches(scope: Scope, normalized: str, session_id=None) -> bool:
    """True only when the file on disk is the one this session was handed (same sha256 and inode)."""
    sp = stamp_path(scope, session_id)
    if sp is None:
        return False
    try:
        want = _read_stamps(sp, session_id).get(normalized)
        return bool(want) and file_identity(normalized) == want
    except Exception:
        return False


def changed_since_read(scope: Scope, normalized: str, session_id=None) -> bool:
    """True when the file no longer has the bytes of this session's stamp (a file gone or unreadable counts).

    False where there is no stamp to hold it against, so such an entry refuses as it did before stamps.
    """
    sp = stamp_path(scope, session_id)
    if sp is None:
        return False
    try:
        want = _read_stamps(sp, session_id).get(normalized)
        if not want:
            return False
        now = file_identity(normalized)
        return now is None or now["sha256"] != want["sha256"]
    except Exception:
        return False


def _stamp_read(scope: Scope, normalized: str, session_id) -> None:
    """Stamp the copy a whole Read just handed over, for the paths the gate can refuse.

    Only where the tracker's folder stands: record_stamps would make a torn-down session folder again.
    """
    tp = tracker_path(scope, session_id)
    if tp is not None and tp.parent.is_dir() and is_in_scope(scope, normalized):
        record_stamps(scope, [normalized], session_id)


# ---------------------------------------------------------------------------
# Subcommand runners — return Result, never exit
# ---------------------------------------------------------------------------

def _deleted_path_advisory(scope: Scope, normalized: str) -> Optional[Result]:
    """Read lane of the deleted-path redirect (tree-conservation plan, item 4).

    Before the first full read of a world path that world/deletions.jsonl says was
    deleted on purpose, name where its content went. The read is still allowed, and
    any error returns None: a hook fails open. This engine returns its output rather
    than printing it, so the payload is hook_helpers.emit_advisory's shape, built here:
    importing hook_helpers would reconfigure the caller's stdio. test_deletion_redirect.py
    pins the two byte for byte.
    """
    if not scope.world_dir:
        return None
    root = str(scope.world_dir).replace("\\", "/").rstrip("/")
    if not normalized.startswith(root + "/"):
        return None
    try:
        from _deletion_record import redirect_note
        note = redirect_note(root, normalized[len(root) + 1:], "Read")
    except Exception:  # noqa: BLE001 - a hook fails open
        return None
    if not note:
        return None
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": note,
            "additionalContext": note,
        },
        "systemMessage": note,
    }
    return (0, json.dumps(payload) + "\n", note + "\n")


def run_gate(scope: Scope, file_path: str, session_id=None) -> Result:
    """gate: exit 0 to allow, exit 2 to block a re-read that is in context."""
    normalized = normalize_path(file_path)

    # read_tracker MUST run before is_in_scope — it clears stale cross-session trackers
    tracked = read_tracker(scope, session_id=session_id)

    # NARROW is_in_scope is load-bearing here — do NOT switch this to
    # is_in_scope_advisory. The block gate must never refuse a core/scripts
    # whole-file re-read ().
    if not is_in_scope(scope, normalized):
        return PASS

    # A tracked entry refuses only while the file is still the copy that was read ().
    if normalized not in tracked or changed_since_read(scope, normalized, session_id):
        return _deleted_path_advisory(scope, normalized) or PASS

    # Already tracked — block. On exit 2 Claude Code hands the model the hook's
    # STDERR and drops its stdout, so the reason goes on stderr; on stdout the
    # model saw a bare hook error naming neither reason nor remedy (guard-2633,
    # rb-11312).
    try:
        rel = os.path.relpath(normalized, str(scope.project_root).replace("\\", "/"))
    except ValueError:
        rel = normalized
    return (2, "", f"Already in context: {rel} — skip re-reading. To re-read it "
                   "anyway (for example to re-measure it after an edit), read a range "
                   "(offset/limit).\n")


def run_record(scope: Scope, file_path: str, session_id=None,
               partial: bool = False) -> Result:
    """record: append path to tracker if in scope.

    partial marks a ranged (offset/limit/pages) read (g-115-3747).
    """
    normalized = normalize_path(file_path)

    # split-read MUST run before is_in_scope — it clears stale cross-session trackers
    full, partial_set = read_tracker_split(scope, session_id=session_id)

    if not is_in_scope_record(scope, normalized):
        return PASS  # Not tracked (recorder scope: advisory + product repos)

    if normalized in full:
        if not partial:
            _stamp_read(scope, normalized, session_id)  # a re-read the gate let through: this is the copy held now
        return PASS  # Already at full fidelity; a later ranged peek adds nothing

    if partial:
        if normalized in partial_set:
            return PASS  # Already recorded as partial
        append_tracker(scope, normalized, session_id=session_id, partial=True)
        return PASS

    # A FULL read supersedes any prior partial: drop the stale marker entry so the
    # dedup gate starts applying (a partial entry is invisible to it by design).
    if normalized in partial_set:
        remove_from_tracker(scope, normalized, session_id=session_id)
    append_tracker(scope, normalized, session_id=session_id)
    _stamp_read(scope, normalized, session_id)
    return PASS


def run_invalidate(scope: Scope, file_path: str, session_id=None,
                   keep_if_stamped: bool = False) -> Result:
    """invalidate: remove path from tracker if present ( routing).

    keep_if_stamped (item 359): leave the entry when the file is still the copy
    `check-file --stamp` handed this session (see stamp_matches).
    """
    normalized = normalize_path(file_path)

    if keep_if_stamped and stamp_matches(scope, normalized, session_id):
        return PASS

    # Allow invalidation of individually tracked files (e.g., aspirations-compact.json)
    for tf in scope.tracked_files:
        if normalized == tf.replace("\\", "/"):
            remove_from_tracker(scope, normalized, session_id)
            return PASS

    # Only invalidate tree nodes — they change during goal execution.
    # world/conventions/** are tracked but procedurally stable (no mid-session edits).
    tree_prefix = scope.tree_prefix
    if not (tree_prefix is not None and normalized.startswith(tree_prefix)):
        return PASS

    remove_from_tracker(scope, normalized, session_id)
    return PASS


def run_check(scope: Scope, names: Sequence[str], session_id=None, peek: bool = False) -> Result:
    """check: print convention file paths NOT yet in tracker.

    peek (loop-entry-gates.py --conventions, a call that must write nothing): the same
    answer, but a tracker naming another session is treated as empty and left on disk
    (peek_tracker), not deleted; the next Read's record deletes it, as it does today.
    """
    if peek:
        stored_sid, tracked, _partial = peek_tracker(scope, session_id)
        if session_id and stored_sid and session_id != stored_sid:
            tracked = set()
    else:
        tracked = read_tracker(scope, session_id=session_id)
    out = []
    for name in names:
        # Framework conventions take priority — continue skips domain fallback.
        # Without the continue, both framework AND domain paths would print for
        # the same name.
        conv_path = normalize_path(scope.conventions_dir / f"{name}.md")
        if conv_path not in tracked and os.path.exists(str(scope.conventions_dir / f"{name}.md")):
            out.append(conv_path)
            continue
        # Fallback: domain conventions in world/conventions/ (only if no framework match)
        if scope.domain_conventions_dir is not None:
            domain_path = normalize_path(scope.domain_conventions_dir / f"{name}.md")
            if domain_path not in tracked and os.path.exists(str(scope.domain_conventions_dir / f"{name}.md")):
                out.append(domain_path)
    return (0, "".join(p + "\n" for p in out), "")


def run_check_file(scope: Scope, file_paths: Sequence[str], session_id=None,
                   partial_aware: bool = False, stamp: bool = False) -> Result:
    """check-file: print untracked paths (in scope only).

    Default output: a bare path per line, where a partially-read file still
    counts as "not in context" — the contract of the FIVE digest-loader
    callers. partial_aware (pre-edit-context-gate only) prefixes ranged-read-
    only paths with "PARTIAL\\t". stamp (item 359) records each printed
    path's identity for `invalidate --keep-if-stamped`.
    """
    full, partial_set = read_tracker_split(scope, session_id=session_id)
    out = []
    printed = []
    for fp in file_paths:
        normalized = normalize_path(fp)
        # WIDER advisory scope (): the read-before-edit advisory covers
        # core/scripts framework-code edits, which the narrow is_in_scope omits.
        if not is_in_scope_advisory(scope, normalized) or normalized in full:
            continue
        if partial_aware and normalized in partial_set:
            out.append(f"PARTIAL\t{normalized}\n")
        else:
            out.append(normalized + "\n")
        printed.append(normalized)
    if stamp:
        record_stamps(scope, printed, session_id)
    return (0, "".join(out), "")


def run_clear(scope: Scope, session_id=None) -> Result:
    """clear: delete the tracker file THIS session uses ().

    The identity loader's stamps go with it. A helper's Read is recorded under this
    session's id, so with the stamps left a helper that read self.md after a
    compaction would pass for this session, and Phase -0.5d would not restore it.
    """
    tp = tracker_path(scope, session_id)
    if tp is not None:
        identity_stamps_path(tp).unlink(missing_ok=True)
    if tp is not None and tp.exists():
        tp.unlink()
        return (0, f"[context-reads] cleared tracker: {tp}\n", "")
    return (0, f"[context-reads] no tracker to clear: {tp}\n", "")


def run_status(scope: Scope, session_id=None) -> Result:
    """status: print tracker contents for debugging — this session's tracker."""
    session_id = session_id
    stored_sid, _path_lines = _read_raw_lines(scope, session_id)
    full, partial_set = read_tracker_split(scope, session_id=session_id)
    if not full and not partial_set:
        return (0, "Context reads tracker: empty (no files tracked)\n", "")
    lines = []
    if stored_sid:
        lines.append(f"Session: {stored_sid}\n")
    lines.append(f"Context reads tracker: {len(full)} full, {len(partial_set)} partial\n")
    # Marker-stripped by the split above — printing raw lines here would hand
    # os.path.relpath a "#partial:/abs/path" string and render it as garbage.
    for path, suffix in ([(p, "") for p in sorted(full)]
                         + [(p, "  (partial)") for p in sorted(partial_set)]):
        try:
            rel = os.path.relpath(path, str(scope.project_root).replace("\\", "/"))
        except ValueError:
            rel = path
        lines.append(f"  {rel}{suffix}\n")
    return (0, "".join(lines), "")


def run_record_prov(scope: Scope, kind: str, value: str, session_id=None) -> Result:
    """record-prov: record one non-file retrieval into the session manifest."""
    append_provenance(scope, kind, value, session_id=session_id)
    return PASS


def run_retrieval_floor(scope: Scope, session_id=None, quiet: bool = False) -> Result:
    """retrieval-floor: exit 0 = this session HAS consulted something.

    THE NEGATIVE IS NARROW AND MUST BE READ AS SUCH (guard-4407) — see the
    CLI's docstring; every consumer of this query is ADVISORY.
    """
    n = count_deliberate_retrievals(scope, session_id=session_id)
    out = "" if quiet else f"{n}\n"
    return (0 if n > 0 else 1, out, "")


def pulse_threshold(threshold=None, environ=None) -> int:
    """The streak at which the pulse fires: the argument, else $RETRIEVAL_PULSE_THRESHOLD of `environ` (os.environ when None),
    else the default. 0 or less disables the pulse."""
    if threshold is None:
        try:
            threshold = int((os.environ if environ is None else environ).get("RETRIEVAL_PULSE_THRESHOLD", "")
                            or DEFAULT_PULSE_THRESHOLD)
        except ValueError:
            threshold = DEFAULT_PULSE_THRESHOLD
    return threshold


def retrieval_pulse_step(scope: Scope, session_id=None, threshold=None, quiet: bool = False, environ=None):
    """(result, state path, state): what one pulse tick says and the state it leaves, with nothing written.

    `state` is the (last_n, streak) the tick leaves in `path`, or None where it leaves nothing (the pulse is off, or has no
    place to keep it). run_retrieval_pulse is this and the write; the hook dispatcher reads this to say what a tick would say
    without starting the child (_retrieval_pulse_fast.py, g-378-18700).
    """
    threshold = pulse_threshold(threshold, environ)
    if threshold <= 0:          # 0 / negative disables the pulse entirely
        return (1, "", ""), None, None

    path = pulse_state_path(scope, session_id=session_id)
    if path is None:
        return (1, "", ""), None, None

    n = count_deliberate_retrievals(scope, session_id=session_id)
    last_n, streak = _read_pulse_state(path)

    # ANY movement in the deliberate count resets the streak, in EITHER
    # direction (the CLI documents why a decrease is a manifest clear).
    if n != last_n:
        return (1, "", ""), path, (n, 0)

    streak += 1
    if streak >= threshold:
        out = "" if quiet else PULSE_ADVISORY.format(n=streak) + "\n"
        return (0, out, ""), path, (n, 0)

    return (1, "", ""), path, (n, streak)


def run_retrieval_pulse(scope: Scope, session_id=None, threshold=None,
                        quiet: bool = False) -> Result:
    """retrieval-pulse: exit 0 = pulse FIRED (advisory printed); exit 1 = silent.

    MUST REUSE count_deliberate_retrievals AND NEVER RE-COUNT THE MANIFEST
    (the g-357-47 layer-2 constraint documented in the CLI).
    """
    result, path, state = retrieval_pulse_step(scope, session_id=session_id, threshold=threshold, quiet=quiet)
    if state is not None:
        _write_pulse_state(path, *state)
    return result


def _repo_value_path(value: str) -> str:
    """The repo-relative path inside a `repo` provenance value, or "" when it has none.

    `rev:path` and `owner/name/path` carry one; a URL names a resource, not a path
    (g-115-15757).
    """
    head, sep, tail = value.partition(":")
    if sep and not tail.startswith("//"):
        return tail
    if not sep and value.count("/") >= 2:
        return value.split("/", 2)[2]
    return ""


def run_provenance_check(scope: Scope, query: str, session_id=None,
                         quiet: bool = False) -> Result:
    """provenance-check: exit 0 = retrieved this session, 1 = not.

    Accepts a URL, a file path, or a tree-node key. File paths are answered
    from the SAME full/partial sets the read tracker already maintains. A whole
    git or gh read (kind `repo`, recorded as `rev:path`) is also answered by its
    bare repo-relative path, exactly: a file name alone does not match.
    """
    query = query.strip()
    hits = []
    repo_path = query.replace("\\", "/")
    repo_path = repo_path[2:] if repo_path.startswith("./") else repo_path

    for kind, ts, value in read_provenance(scope, session_id=session_id):
        if value == query or (kind == "repo" and repo_path and _repo_value_path(value) == repo_path):
            hits.append((kind, ts, value))

    # File-path lane: a tracked path is provenance too, recorded by the Read hook.
    full, partial = read_tracker_split(scope, session_id=session_id)
    normalized = normalize_path(query)
    if normalized in full:
        hits.append(("read", "", normalized))
    elif normalized in partial:
        hits.append(("read-partial", "", normalized))

    if not hits:
        if not quiet:
            return (1, f"NOT RETRIEVED this session: {query}\n", "")
        return (1, "", "")

    if not quiet:
        lines = []
        for kind, ts, value in hits:
            when = ts or "(this session)"
            lines.append(f"RETRIEVED\t{kind}\t{when}\t{value}\n")
        return (0, "".join(lines), "")
    return (0, "", "")


def run_provenance_checks(scope: Scope, queries, session_id=None, quiet: bool = False,
                          runner=run_provenance_check) -> Result:
    """provenance-check with several queries: one verdict line each, in order (item 505).

    One query is run_provenance_check itself, unchanged. With several, each line names
    its query: `RETRIEVED this session: <q>` with the hit lines indented under it,
    `NOT RETRIEVED this session: <q>`, or `unknown (<reason>): <q>` when the query could
    not be checked (no manifest to read, a store that will not read, a runner that
    raised or answered another exit). Exit 0 only when every query was retrieved, so a
    miss or an unchecked query is never hidden behind the others. --quiet prints no
    stdout; an unknown still goes to stderr, so a blind read is never silent.
    """
    queries = list(queries)
    if len(queries) == 1:
        return runner(scope, queries[0], session_id=session_id, quiet=quiet)
    blind = None if tracker_path(scope, session_id) is not None else "no agent bound: no manifest to read"
    out, err, all_retrieved = [], [], True
    for raw in queries:
        q = raw.strip()
        reason = blind
        if reason is None:
            try:
                rc, text, _e = runner(scope, raw, session_id=session_id, quiet=False)
            except Exception as exc:  # any failure to check is unknown, never a negative
                reason = f"{type(exc).__name__}: {exc}".replace("\n", " ").strip()
            else:
                if rc == 0:
                    out.append(f"RETRIEVED this session: {q}\n")
                    out.extend("  " + ln[len("RETRIEVED\t"):] + "\n"
                               for ln in text.splitlines() if ln.startswith("RETRIEVED\t"))
                    continue
                if rc == 1:
                    out.append(f"NOT RETRIEVED this session: {q}\n")
                    all_retrieved = False
                    continue
                reason = f"exit {rc}"
        all_retrieved = False
        (err if quiet else out).append(f"unknown ({reason}): {q}\n")
    return (0 if all_retrieved else 1, "" if quiet else "".join(out), "".join(err))

