#!/usr/bin/env python3
"""Structured precondition evaluator — domain-agnostic predicate library.

Used by goal-selector.py to filter goals whose declared preconditions aren't
yet satisfied, and by aspirations-execute pre-claim re-check.

Predicate types:
  file_exists_after    — glob matches exist with written-time >= cutoff (on an own-cloud
                         box a governed file is dated by its STORE time, never by its
                         local mtime, which is the moment this box pulled it)
  command_succeeds     — allowlisted bash script returns exit 0
  goal_completed_after — another goal's completion timestamp >= cutoff
  file_check           — glob matches exist (no cutoff) — simple existence check
  metric_threshold     — allowlisted script emits count/int; compared against min/max
  after_time           — wall-clock anchor + delay_seconds elapsed (Monitor goals)
  vcs_commits_since    — repo has >= min_count commits since a cutoff (event-gate)
  pr_merged            — GitHub PR is MERGED (branch-per-goal estates: gates a
                         stacked goal on its foundation PR reaching main, not
                         just the foundation GOAL completing — g-115-2593/rb-3995)
  pr_ready             — GitHub PR is not a draft (open and marked ready, or merged):
                         a wait that ends at the ready flip, not the merge (g-115-15735)

Unknown types, malformed predicates, and evaluator errors all fail closed for
the offending predicate but NEVER crash the caller. The selector/caller
decides what to do with a failed result.
"""

import contextlib
import fnmatch
import functools
import glob
import importlib.util
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# resolve_file_path is REQUIRED for the world/ and meta/ virtual-prefix convention.
# Never substitute `PROJECT_ROOT / path` — world/ and meta/ are external directories
# configured in <agent>/local-paths.conf. See .claude/rules/path-resolution.md.
from _paths import (PROJECT_ROOT, WORLD_DIR, resolve_file_path,
                    agent_dir as _agent_dir, agents_root as _agents_root)
from _proc_tree import run_with_tree_kill
from gates import net_backoff as _net_backoff  # noqa: E402  (: the time limit of a stored wait)


CLOCK_SKEW_GRACE_SECONDS = 60
DEFAULT_COMMAND_TIMEOUT = 30
MAX_COMMAND_TIMEOUT = 120
ALLOWED_COMMAND_PREFIXES = (
    "bash core/scripts/",
    "bash world/scripts/",
    # --- : the two invocations the framework MANDATES elsewhere ---
    # Both were previously unexpressible, so the fleet routed around the
    # evaluator by inventing type names that fail silently. Measured on the
    # live corpus: 29 checks failed the allowlist, and these two shapes are
    # why. Each entry below is required by a rule, not a convenience:
    #
    #  * pytest — guard-955 MANDATES a `STORAGE_BACKEND=local` prefix on any
    #    test runner (it prevents the S3-key collision that truncated
    #    world/aspirations.jsonl on 2026-07-09). A command cannot both start
    #    with an env assignment and start with "bash core/scripts/", so the
    #    canonical run-the-tests check — which 76% of invented type names are
    #    trying to express — could not be written at all. The env prefix is
    #    stripped by _strip_env_prefix before matching, so the assignment is
    #    tolerated rather than the allowlist being loosened to "anything".
    #
    #  * source _paths.sh && bash "$WORLD_PATH/... — .claude/rules/path-resolution.md
    #    REQUIRES this shape for world scripts, because the PreToolUse[Bash]
    #    hooks do NOT rewrite the `world/` virtual prefix; a bare
    #    `bash world/scripts/x.sh` typed into a Bash tool call dies rc=127.
    #    That is why this entry was added, and it is still the right entry.
    #
    #    WHAT IT IS NOT: a second dead allowlist entry. This comment said
    #    exactly that until , and the claim is FALSE INSIDE THIS
    #    MODULE — which is the only place ALLOWED_COMMAND_PREFIXES is
    #    consulted. `_eval_command_succeeds` rewrites `bash world/X Y` to
    #    `bash <quoted absolute WORLD_DIR/X> Y` before running it, so the
    #    evaluator performs for itself the rewrite the hooks decline to do,
    #    and "bash world/scripts/" is not merely reachable here — it is the
    #    form that WORKS. Read the two layers apart: DEAD at the shell/hook
    #    layer, LIVE at the evaluator layer, same string.
    #
    #    MEASURED, not reasoned (alpha, hostname desktop-host, uname -s
    #    MINGW64_NT-10.0-19045, Python 3.12.10, 2026-09-07T11:38Z, recorded
    #    on ): through this evaluator at timeout_seconds=120, the
    #    literal `bash world/scripts/` form returned lodestar-ranked-
    #    retrieval-gate.sh in 0.13s exit 2 and gate-d-outcome-stream-ready.sh
    #    in 0.28s exit 1 — the SCRIPTS' own verdicts, not path failures.
    #    Control in the same run: `bash core/scripts/platform-check.sh --os
    #    windows`, 0.27s exit 0.
    #
    #    The sibling entry above it has the OPPOSITE history and is worth
    #    keeping straight: `source core/scripts/_paths.sh && bash ` is the
    #    shape the rules mandate, and it was the one silently dying rc=127 —
    #    on POSIX, under dash, where `source` is not a builtin (,
    #    fixed; see the comment in `_eval_command_succeeds`). So of the two,
    #    the entry this block called dead was working and the entry it called
    #    live was not.
    "python3 -m pytest",
    "python -m pytest",
    "py -3 -m pytest",
    "source core/scripts/_paths.sh && bash ",
)

# --- Vocabulary normalization () ----------------------------------
# READ-TIME aliasing only. Stored goal records are NEVER rewritten: a migration
# that rewrote 60 records to match a new vocabulary would be a destructive
# whole-value write over `verification` (guard-2444).
#
# WHY THE READER IS THE SIDE THAT CHANGES (guard-1565 participant census):
# guard-1565 says change the MINORITY spelling. Measured over the live corpus,
# the invented names are the MAJORITY — command_check alone is 44 against 2 for
# the canonical command_succeeds — so the evaluator is the deviant party here,
# not the authors. This is not a tolerance shim for sloppy writing; it is the
# reader adopting the spelling its own corpus actually uses.

TYPE_ALIASES: Dict[str, str] = {
    "command_check": "command_succeeds",
    "command":       "command_succeeds",
    "test":          "command_succeeds",
    "test_check":    "command_succeeds",
    "test_run":      "command_succeeds",
    "grep":          "command_succeeds",
    "grep_check":    "command_succeeds",
    "artifact_check": "file_check",
}

# TYPE-SCOPED, never global. `target` means PATH inside file_check and COMMAND
# inside the command-ish types — a single global target->path table would
# silently mis-map every command-ish check that holds its command in `target`.
# This is the single easiest way to get this fix wrong, and
# test_check_vocabulary.py carries a case that FAILS under a global mapping.
FIELD_ALIASES: Dict[str, Dict[str, str]] = {
    "file_check":        {"target": "path", "file": "path", "pattern": "path"},
    "file_exists_after": {"target": "path", "file": "path"},
    "command_succeeds":  {"target": "command", "cmd": "command", "script": "command"},
    "metric_threshold":  {"target": "command", "cmd": "command"},
}

# Types whose author is HONESTLY declaring "this cannot be machine-checked".
# Before this existed the only way to express that was to fake a checkable type,
# which then failed closed and made the goal permanently uncloseable. Giving the
# intent a real name is the fix; see _eval_not_machine_checkable.
NOT_MACHINE_CHECKABLE_ALIASES: Dict[str, str] = {
    "manual":          "not_machine_checkable",
    "manual_check":    "not_machine_checkable",
    "manual_review":   "not_machine_checkable",
    "narrative":       "not_machine_checkable",
    "llm_verify":      "not_machine_checkable",
}

import re as _re
# ONE leading `KEY=VALUE ` assignment, e.g. `STORAGE_BACKEND=local python3 -m pytest`.
_ENV_ASSIGNMENT_ONE = _re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)=(\S*)\s+')

# Env names safe to strip before allowlist matching. ALLOWLIST, not a denylist:
# the legitimate need is narrow (guard-955's STORAGE_BACKEND, the RUNTIME_DIR
# test-isolation seam, unbuffering), while the set of variables that redirect
# execution is open-ended and platform-specific (PATH, LD_PRELOAD, LD_AUDIT,
# DYLD_INSERT_LIBRARIES, BASH_ENV, ENV, SHELLOPTS, IFS, PYTHONPATH, PYTHONHOME,
# PYTHONSTARTUP, NODE_OPTIONS, PERL5LIB, GIT_SSH_COMMAND, ...). A denylist of
# that set is a list you are always one entry behind on. Adding a name here is a
# one-line agent-capable framework edit; guessing wrong in the other direction
# silently voids the allowlist.
_SAFE_ENV_NAMES = frozenset({
    "STORAGE_BACKEND", "RUNTIME_DIR", "PYTHONUNBUFFERED", "RUN_DEFERRED",
    "EXTERNAL_WAIT", "TZ", "WAKE_DEBOUNCE_SECONDS",
})
_SAFE_ENV_PREFIXES = ("MIND_",)


def _is_safe_env_name(name: str) -> bool:
    return name in _SAFE_ENV_NAMES or name.startswith(_SAFE_ENV_PREFIXES)


def _strip_env_prefix(command: str) -> str:
    """Drop leading env-var assignments before allowlist matching — but ONLY
    assignments to names on the safe list.

    guard-955 mandates prefixing test runners with STORAGE_BACKEND=local, which
    is exactly what made the mandated invocation unmatchable by a startswith
    allowlist. Stripping that assignment restores the allowlist's job.

    THE NAME CHECK IS THE SECURITY BOUNDARY, and stripping unconditionally
    silently voids the allowlist (measured g-115-5186, caught by the goal's own
    fresh-eyes pass on the committed code). The allowlist constrains WHICH
    PROGRAM runs; an execution-controlling variable changes what that program
    then executes, so `PATH=/tmp/evil bash core/scripts/run-full-suite.sh`
    passes a program-name check while running attacker-chosen code. Asserting
    that 'FOO=bar rm -rf /' is still refused does NOT cover this: that tests
    naming a DIFFERENT program, not REDIRECTING the named one.

    An unsafe name is deliberately NOT stripped rather than separately refused —
    the assignment stays at the front, so the remainder fails the startswith on
    its own and there is only one refusal path to reason about."""
    out = command or ""
    while True:
        m = _ENV_ASSIGNMENT_ONE.match(out)
        if not m or not _is_safe_env_name(m.group(1)):
            return out
        out = out[m.end():]


def _command_allowed(command: str) -> bool:
    """Single source of truth for the allowlist decision (was duplicated at two
    call sites, which is how they could drift)."""
    return any(_strip_env_prefix(command).startswith(p)
               for p in ALLOWED_COMMAND_PREFIXES)


def normalize_check(check: dict) -> dict:
    """Return a COPY of `check` with aliased type + type-scoped field names.

    Pure and non-mutating: the caller's dict — and therefore the stored goal
    record it came from — is never touched. Aliases only ever ADD a canonical
    key; an existing canonical key always wins, so a check that already speaks
    the canonical vocabulary passes through byte-identical.

    Order is load-bearing: the TYPE is resolved FIRST, because the field table
    is keyed by the canonical type. Resolving fields first would look up
    `command_check` in FIELD_ALIASES, miss, and recover nothing."""
    if not isinstance(check, dict):
        return check
    out = dict(check)
    raw_type = out.get("type", "")
    if raw_type is not None and not isinstance(raw_type, str):  # every table is keyed by text
        raw_type = out["type"] = str(raw_type)
    canon = NOT_MACHINE_CHECKABLE_ALIASES.get(raw_type) or TYPE_ALIASES.get(raw_type)
    if canon:
        out["type"] = canon
        out.setdefault("_aliased_from", raw_type)
    for src, dst in FIELD_ALIASES.get(out.get("type", ""), {}).items():
        if dst not in out and src in out:
            out[dst] = out[src]
            out.setdefault("_field_aliased", {})[src] = dst
    return out


# _eval_not_machine_checkable is defined further down, beside the other
# evaluators — it returns a PredicateResult, which is not declared until after
# this block.


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------

@dataclass
class PredicateResult:
    passed: bool
    type: str
    predicate_id: Optional[str] = None
    observed_value: Any = None
    reason: str = ""
    # THE THIRD VERDICT (). `passed` alone conflated two different
    # things: "I evaluated the condition and it is not met" (transient, and it
    # self-clears when the world changes) and "I cannot evaluate this condition
    # at all" (PERMANENT — no world change will ever flip it). Both surfaced as
    # passed:false, so every consumer — the selector filter, the two defer
    # sweeps, a human reading `goal-selector.sh blocked` — read them
    # identically. MEASURED 2026-09-05: 3 live goals (2 HIGH, one in the
    # standing strategic-focus lane) carried a command_succeeds precondition
    # whose command was not in ALLOWED_COMMAND_PREFIXES; the refusal returned
    # passed:false, the goals were filtered with block_reason=precondition_unmet
    # forever, and both re-probe sweeps re-derived the same false every 2h.
    # This is the guard-1760 / rb-245 class: a probe that CANNOT LOOK reports
    # identically to one that looked and found nothing.
    #
    # `evaluable=False` is set ONLY where the verdict was reached WITHOUT any
    # measurement of the world: static validation of the predicate itself
    # (missing/invalid required fields, unsupported type / condition / extract
    # mode), an allowlist policy refusal, or an unresolvable reference. Runtime
    # probe failures — timeout, OSError, non-zero rc, "goal not found yet" —
    # stay evaluable=True on purpose: they ARE measurements of a transient
    # world and they do self-clear.
    #
    # FAIL DIRECTION IS UNCHANGED, DELIBERATELY: an unevaluable predicate still
    # returns passed=False (fail closed). This field makes the difference
    # VISIBLE without moving the gate — so a consumer that reads only `passed`
    # is exactly as safe as it was before this field existed (guard-3328: the
    # branch nobody wrote inherits the pre-existing behaviour, and here that
    # inheritance is correct), while a consumer that reads `evaluable` learns
    # the gate is permanent and the fix is to EDIT the predicate, not to wait.
    evaluable: bool = True
    # The shell could not START the command (rc 126/127; ): no measurement was taken, yet a
    # missing script can appear after a pull, so this stays evaluable=True and does NOT join the
    # PERMANENT class above. The flag is how a consumer tells "could not run" from "ran and read below min".
    launch_failed: bool = False
    evaluated_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%dT%H:%M:%S"))

    def to_dict(self) -> dict:
        return asdict(self)


def _unevaluable(ptype: str, pid: Optional[str], *, reason: str,
                 observed_value: Any = None) -> PredicateResult:
    """A predicate the evaluator CANNOT evaluate as written ().

    Fails closed (passed=False — unchanged from before this helper existed)
    but flags `evaluable=False` so consumers can tell a PERMANENT gate from a
    transient one. Use it only where no world measurement was taken; see the
    `evaluable` field comment above for the line.
    """
    return PredicateResult(passed=False, type=ptype, predicate_id=pid,
                           observed_value=observed_value, reason=reason,
                           evaluable=False)


# ---------------------------------------------------------------------------
# after_ref resolution (shared by file_exists_after and goal_completed_after)
# ---------------------------------------------------------------------------

def _to_local_naive(dt: datetime) -> datetime:
    """Convert tz-aware datetime to local naive; pass naive datetimes through."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


def resolve_after_ref(after_ref: str) -> Optional[datetime]:
    """Resolve 'git:<sha>' | 'iso:<timestamp>' | 'file:<path>' to a datetime.

    Returns None on any failure — callers must treat None as "predicate fails,
    reason: unresolvable ref" (don't silently pass).
    """
    if not isinstance(after_ref, str) or ":" not in after_ref:
        return None
    kind, _, ref = after_ref.partition(":")
    kind = kind.strip().lower()
    ref = ref.strip()
    if not ref:
        return None

    # Timezone policy: the codebase convention (CLAUDE.md) is naive-local
    # timestamps. Any tz-aware input is converted to local wall-clock time
    # before being returned naive. Do NOT change this without also updating
    # the file-mtime comparison, which is local-naive via datetime.fromtimestamp.
    if kind == "iso":
        try:
            return _to_local_naive(datetime.fromisoformat(ref))
        except (ValueError, TypeError):
            return None

    if kind == "file":
        p = resolve_file_path(ref)
        if not p.exists():
            return None
        return datetime.fromtimestamp(p.stat().st_mtime)

    if kind == "git":
        try:
            out = subprocess.run(
                ["git", "show", "-s", "--format=%cI", ref],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if out.returncode != 0:
                return None
            iso = out.stdout.strip()
            if not iso:
                return None
            return _to_local_naive(datetime.fromisoformat(iso))
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return None

    return None


# ---------------------------------------------------------------------------
# Goal lookup (shared by goal_completed_after and vcs_commits_since)
# ---------------------------------------------------------------------------

def _goal_queue_paths() -> List[Path]:
    """World live, world archive, then EVERY agent queue (sorted by agent name).

    NOT just the bound agent's (g-353-108, defect 2). Appending only
    `MIND_AGENT`'s queue made referent resolution depend on which agent
    happened to be bound and which box ran the check: the same predicate
    returned different answers in different sessions, silently. Resolution of
    a shared referent must not vary by observer, so every queue is searched.
    Routed through `agents_root()` per CLAUDE.md "Agent-dir Resolution" — never
    a `PROJECT_ROOT / name` join — so a layout move does not blind this scan."""
    import aspirations as asp_mod

    paths = [Path(asp_mod.LIVE_PATH), Path(asp_mod.ARCHIVE_PATH)]
    try:
        paths.extend(sorted(_agents_root().glob("*/aspirations.jsonl")))
    except OSError:
        # An unreadable agents root must not break world-lane resolution.
        pass
    return paths


# One parse of each goal queue per selector run (). Every goal_completed_after and
# vcs_commits_since predicate resolves its referent by parsing the world live store, its archive and
# every agent queue: measured 2026-11-28 on one fleet box, 85.8 MB and 0.8 s of parse per lookup,
# about 35 lookups per `goal-selector.sh blocked`, 3.7 GB of its 4.0 GB of reads. Inside
# goal_store_memo() a queue file is parsed once and reused while its mtime and size are unchanged.
# Off by default: the daemon evaluates checks through gates/check_schema and lives for days, so a
# standing memo would pin the parsed stores (about 180 MB) in it. Callers only read the records.
_GOAL_STORE_MEMO: Optional[Dict[str, Any]] = None
_GOAL_STORE_MEMO_DEPTH = 0
_GOAL_STORE_MEMO_LOCK = threading.Lock()


@contextlib.contextmanager
def goal_store_memo():
    """Within the block, each goal queue file is parsed at most once per (mtime, size)."""
    global _GOAL_STORE_MEMO, _GOAL_STORE_MEMO_DEPTH
    with _GOAL_STORE_MEMO_LOCK:
        if _GOAL_STORE_MEMO_DEPTH == 0:
            _GOAL_STORE_MEMO = {}
        _GOAL_STORE_MEMO_DEPTH += 1
    try:
        yield
    finally:
        with _GOAL_STORE_MEMO_LOCK:
            _GOAL_STORE_MEMO_DEPTH -= 1
            if _GOAL_STORE_MEMO_DEPTH == 0:
                _GOAL_STORE_MEMO = None


def _read_goal_queue(path: Path, asp_mod) -> list:
    """`asp_mod.read_jsonl(path)`, served from goal_store_memo() while it is active."""
    memo = _GOAL_STORE_MEMO
    if memo is None:
        return asp_mod.read_jsonl(path)
    try:
        st = path.stat()
    except OSError:
        return asp_mod.read_jsonl(path)
    key = (st.st_mtime_ns, st.st_size)
    # Held across the parse, so the staged pass's threads wait for one parse instead of each doing it.
    with _GOAL_STORE_MEMO_LOCK:
        hit = memo.get(str(path))
        if hit is not None and hit[0] == key:
            return hit[1]
        items = asp_mod.read_jsonl(path)
        memo[str(path)] = (key, items)
        return items


def _resolve_goal_referent(goal_id: str):
    """-> (record | None, disposition, status). Never raises on a missing store.

    disposition is one of:
      "live" | "archived" | "agent" — a real record was found; `status` is its
          own status field and the caller may read its timestamps.
      "evicted"  — no record survives, but an aspiration's `archived_census`
          records the id as terminal. `status` is the census status
          ("completed", "skipped", ...). THERE IS NO TIMESTAMP in this case.
      "unknown"  — no record and no census entry. Genuinely unresolvable here.

    A retire-time disposition does NOT mask the census (g-115-15782). An
    archived row carrying `stranded_on_retire` (g-115-2860) is bookkeeping the
    retirement wrote while the goal was still open, never a decision about the
    goal; when the live store kept running it and later evicted it as
    completed, the census holds the outcome and the archived "skipped" row is
    only older. That one pair resolves "evicted"/"completed", as if the
    archive row were absent. Every other archived row, and every other census
    status, resolves as before: only a census "completed" changes a verdict,
    because a stranded "skipped" and the other terminal statuses are the same
    decided NO.

    Replaces the old `_lookup_goal_record`, whose live+archive+bound-agent scan
    could not see the eviction census and so reported an evicted-COMPLETED goal
    as simply absent (g-353-108, guard-6762). Callers MUST branch on the
    disposition: "unknown" is unevaluable, "evicted" is a decided terminal
    disposition with no instant attached."""
    import aspirations as asp_mod
    from _goal_census import evicted_status_in

    census_sources: List[list] = []

    def _census_status():
        # First world store whose archived_census lists the id, else None.
        for items in census_sources:
            status = evicted_status_in(items, goal_id)
            if status:
                return status
        return None

    paths = _goal_queue_paths()
    for idx, path in enumerate(paths):
        if not path.exists():
            continue
        items = _read_goal_queue(path, asp_mod)
        if idx < 2:
            # Only the world stores carry an archived_census; keep the parsed
            # items so the census pass below re-reads nothing (guard-6972).
            census_sources.append(items)
        res = asp_mod.find_goal_in_aspirations(items, goal_id)
        if res:
            rec = res[2]["goals"][res[1]]
            disp = ("live", "archived")[idx] if idx < 2 else "agent"
            if (disp == "archived" and rec.get("stranded_on_retire") is True
                    and _census_status() == "completed"):
                # : the retire-time disposition case in the docstring.
                return None, "evicted", "completed"
            return rec, disp, rec.get("status")

    status = _census_status()
    if status:
        return None, "evicted", status

    return None, "unknown", None


# ---------------------------------------------------------------------------
# Type handlers — each returns PredicateResult
# ---------------------------------------------------------------------------

# Glob metacharacters, as `glob` itself reads them.
_GLOB_MAGIC = "*?["


def _store_written_times(abs_pattern: str) -> Optional[Dict[str, float]]:
    """The STORE's written-time, in epoch seconds, of every path matching the glob
    `abs_pattern`; None when the local mtime is already the right clock.

    `glob` plus `os.path.getmtime` read the LOCAL mirror, and on an own-cloud box a
    mirror file's mtime is the moment THIS box pulled it, not when the file was
    written (g-115-15248). A file written before the anchor but pulled after it
    reads fresh, and a file written after it but not yet pulled is invisible to
    `glob`, so one predicate fired early on one box and never on another. The store
    holds the clock both cases need, the LastModified of each object, listed here in
    one paginated pass.

    A directory match is dated by the newest object beneath it, because the store
    holds no directory objects. The listing is flat under the pattern's literal
    prefix, so a pattern rooted at a large tree lists every object beneath it: root
    the pattern in the narrowest folder that holds the files. The store wins for a
    file it holds, so a local edit to a stored file reads as not yet fresh until its
    push lands (minutes); a mirror mtime cannot tell that edit from a pull.

    None means the local mtime stands: a local backend, or a pattern under no
    governed root (a repo file, a product repo), which the store never holds. Any
    store error propagates, and the caller fails closed instead of falling back to
    the clock this function exists to replace.
    """
    from storage_backend import get_backend

    backend = get_backend()
    if getattr(backend, "name", "") != "own-cloud":
        return None
    parts = Path(abs_pattern).parts
    magic_at = next((i for i, part in enumerate(parts)
                     if any(ch in part for ch in _GLOB_MAGIC)), None)
    split = len(parts) - 1 if magic_at is None else magic_at
    base, rest = Path(*parts[:split]), parts[split:]
    try:
        key_base = backend._s3_key(base)
    except ValueError:
        return None  # under no governed root: the store never holds it
    if key_base.endswith("/."):  # the root itself maps to '<prefix>/.'
        key_base = key_base[:-2]
    key_base = key_base.rstrip("/") + "/"
    # S3 narrows the listing to the literal head of the first component, up to its
    # first metacharacter ('fire15*' lists only fire15...), as glob's own literal does.
    literal = rest[0]
    for i, ch in enumerate(literal):
        if ch in _GLOB_MAGIC:
            literal = literal[:i]
            break

    times: Dict[str, float] = {}
    token = None
    while True:
        kw = {"Bucket": backend.bucket, "Prefix": key_base + literal}
        if token:
            kw["ContinuationToken"] = token
        resp = backend.s3.list_objects_v2(**kw)
        for obj in resp.get("Contents", []):
            comps = obj["Key"][len(key_base):].split("/")
            if len(comps) < len(rest) or not comps[-1]:  # not a 'folder/' marker key
                continue
            # glob's rule per component: fnmatch, and a leading dot matches only a
            # pattern that spells it. Keys are case-sensitive, so no normcase.
            if not all((not c.startswith(".") or p.startswith("."))
                       and fnmatch.fnmatchcase(c, p) for c, p in zip(comps, rest)):
                continue
            path = str(base.joinpath(*comps[:len(rest)]))
            times[path] = max(times.get(path, 0.0), obj["LastModified"].timestamp())
        if not resp.get("IsTruncated"):
            return times
        token = resp.get("NextContinuationToken")
        if not token:
            raise RuntimeError("store listing truncated without a continuation token")


def _eval_file_exists_after(p: dict) -> PredicateResult:
    pid = p.get("id")
    path_pattern = p.get("path", "")
    after_ref = p.get("after_ref", "")
    min_count = int(p.get("min_count", 1))

    if not path_pattern or not after_ref:
        return _unevaluable("file_exists_after", pid,
                               reason="missing required field: path and after_ref")

    cutoff = resolve_after_ref(after_ref)
    if cutoff is None:
        return _unevaluable("file_exists_after", pid,
                               reason=f"unresolvable after_ref: {after_ref}")

    grace_cutoff_ts = cutoff.timestamp() - CLOCK_SKEW_GRACE_SECONDS
    # resolve_file_path handles world/, meta/, and absolute paths; glob
    # wildcards in the tail are preserved through Path semantics.
    abs_pattern = str(resolve_file_path(path_pattern))
    matches = glob.glob(abs_pattern)
    try:
        store_times = _store_written_times(abs_pattern)
    except Exception as e:
        # A store we cannot read is a TRANSIENT world, so `evaluable` stays True
        # (the  line: only a predicate that cannot be evaluated AS
        # WRITTEN is flagged permanent). Fail closed and never judge from the
        # local mirror, whose mtime is the pull time this check must not trust.
        # The exception text rides observed_value and NEVER the reason: the filing
        # gate substring-matches reasons ("missing", "unsupported", ...), so an
        # error message carrying one of those words would read as a malformed
        # check and refuse a well-formed one (guard-3296).
        return PredicateResult(
            passed=False, type="file_exists_after", predicate_id=pid,
            observed_value={"mtime_source": "store",
                            "error": f"{type(e).__name__}: {e}"},
            reason="store unreadable, not judged from the local mirror")
    # A file the store holds is dated by the store; one it does not hold was
    # written HERE (never pulled), so its local mtime is its written-time.
    written = dict(store_times or {})
    for m in matches:
        if m not in written:
            written[m] = os.path.getmtime(m)
    fresh = [m for m, ts in written.items() if ts >= grace_cutoff_ts]

    passed = len(fresh) >= min_count
    return PredicateResult(
        passed=passed,
        type="file_exists_after",
        predicate_id=pid,
        observed_value={"matches": len(written), "fresh": len(fresh), "cutoff": cutoff.isoformat(),
                        "mtime_source": "local" if store_times is None else "store"},
        reason=("ok" if passed else
                f"found {len(fresh)} fresh of {len(written)} total (need {min_count})"),
    )


# Opt-in result cache for command_succeeds (). The selector evaluates
# preconditions on EVERY pass, so a command that calls a per-call-billed external
# service bills at the pass rate: measured 2026-10-21, one such gate made ~700
# paid calls a day once its defer lapsed (). `cache_ttl_minutes` bounds
# that to one run per command per TTL per agent on each checkout (the memo is a
# local file, and the selector evaluates preconditions before its eligibility
# filter, so every agent's selector pays it). OPT-IN, never a default: a memo
# delays the selector's view of a flipped gate by up to the TTL, which only a
# paid or slow command is worth. The callers that must measure NOW pass
# command_cache=False: the pre-claim re-check (_cli_goal) and verification
# (verify-check-eval.py), where a reused verdict would carry a goal past a gate
# that flipped since selection, or fail one whose work succeeded. They skip the
# read but still store what they measured, so the next cached read sees the
# newest verdict. A re-check failure that stored nothing left the selector's
# older pass in the memo, and precondition-defer-recheck cleared the defer that
# failure had just set, on every sweep until the TTL lapsed
# (msg-20261028-220441-alpha-2858).
# The load/store helpers are shared with pr_merged (below).
COMMAND_CACHE_FILE = "command-result-cache.json"


def _paid_probe_floor_seconds(command: str) -> float:
    """The world registry's cache floor for a paid command, in seconds (guard-7798, ).

    0.0 when the command is not registered, and on ANY error: a registry fault must never
    stop a precondition from being evaluated, only from being bounded."""
    try:
        from gates.paid_probe import floor_minutes  # noqa: PLC0415
        return floor_minutes(command) * 60
    except Exception:
        return 0.0


# A FAILED command_succeeds carries the head of the command's own stdout ().
# A gate script says what its exit MEANS there (0 OPEN / 1 CLOSED / 2 UNKNOWN); "exit 2"
# alone read as "gate still true" in three stalled-goal sweeps. The marker splits the
# exit text from the script's words so gates.check_schema.is_schema_failure judges only
# the text BEFORE it: a script that prints "missing" must never read as a malformed check.
STDOUT_HEAD_MARK = " | stdout: "
STDOUT_HEAD_CHARS = 160


def _stdout_head(raw) -> str:
    """First STDOUT_HEAD_CHARS of a command's stdout, whitespace collapsed to one line."""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    return " ".join(text.split())[:STDOUT_HEAD_CHARS]


#: Exit codes a shell uses when it could not START the command: 126 = found but not
#: executable, 127 = not found. Nothing was measured, so they are not a verdict on the gate.
LAUNCH_FAILURE_RCS = (126, 127)


def _resolve_run_command(command: str) -> str:
    """The command string the evaluator actually hands to the shell ().

    ``bash world/X`` becomes ``bash <quoted absolute WORLD_DIR/X>`` so a WORLD_DIR path
    with spaces does not split. A ``bash <file>.py`` target is run by the framework's own
    interpreter instead of bash: bash parses a Python file as shell and exits rc=2 with
    empty stdout, which the extractors then read as an ordinary unmet gate. Only the
    leading ``bash`` word is swapped, so the rest of the line (arguments, pipes,
    redirections) reaches the shell untouched. A ``.py`` target that does not exist stays
    with bash, which exits 127 for it: a launch failure. Under the interpreter it exited 2
    ("can't open file"), which read as an ordinary closed gate and was cached (fresh-eyes
    review, 2026-12-06).
    """
    run_command = command
    if command.startswith("bash world/"):
        tail = command[len("bash world/"):]
        script_rel, _, rest = tail.partition(" ")
        script_abs = str(Path(WORLD_DIR) / script_rel)
        # : on an own-cloud box the local world tree is a read-through
        # cache, so a gate can run THIS box's stale copy while the store holds the
        # reducer's edit (measured 2026-12-21T22:29Z, : the gate passed
        # on the old wake.sh, claim-top offered the goal a day early). Refresh the
        # governed copy from the store before executing it — best-effort: a refresh
        # failure reports on stderr and the run proceeds on the local copy, and the
        # local backend's refresh is a no-op (rb-3591 raw-reader class, _fresh_read).
        from _fresh_read import refresh_for_read  # noqa: PLC0415
        refresh_for_read(Path(script_abs), label="predicate-wake")
        run_command = "bash " + shlex.quote(script_abs) + ((" " + rest) if rest else "")
    if run_command.startswith("bash "):
        try:
            words = shlex.split(run_command)
        except ValueError:
            return run_command
        if len(words) >= 2 and words[1].endswith(".py"):
            target = Path(words[1])
            if "$" not in words[1] and not (target if target.is_absolute() else PROJECT_ROOT / target).is_file():
                return run_command
            return shlex.quote(sys.executable) + run_command[len("bash"):]
    return run_command


def _first_stderr_line(raw) -> str:
    try:
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw or "")
    except Exception:  # noqa: BLE001 - a reason is never worth raising for
        return ""
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:STDOUT_HEAD_CHARS]
    return ""


def _launch_failure(ptype: str, pid: Optional[str], rc: int, stderr) -> PredicateResult:
    """A command the shell could not launch: launch_failed, with the rc and the first stderr line."""
    detail = _first_stderr_line(stderr)
    return PredicateResult(False, ptype, pid, observed_value=rc, launch_failed=True,
                           reason=f"command could not launch: exited rc={rc}" + (f": {detail}" if detail else ""))


def syntax_error(command: str, timeout_s: int = 10) -> "str | None":
    """The first line of bash's complaint when it CANNOT PARSE this command, or None.

    g-378-17228: a stored command with a syntax error (measured live: g-383-110's
    pc-383110-pr1209, an unterminated quote) exited rc=2 and read as an ordinary
    measured failure — "exit 2", evaluable=True — so the goal's gate looked like a
    world verdict instead of an unopenable gate, and the precondition setter's dry
    run answered ok:true for an entry that could never pass. `bash -n` parses without
    executing and separates the two: rc 2 is a syntax error (the command text itself
    is broken), rc 127 is a missing file (a launch failure, NOT a syntax error — the
    script may appear after a pull), rc 0 is parseable.

    FAILS OPEN by design: no bash, a timeout, or any other rc returns None. A
    checker that cannot run must never block a command (guard-142, the same rule
    _pr_facts follows). This is a STATIC check of the predicate text: it measures
    nothing about the world, so a caller that gets a string here may refuse the
    entry outright.
    """
    if not command or not isinstance(command, str):
        return None
    try:
        # The command TEXT goes to bash on STDIN, never as an argv element: with
        # `bash -n <string>` the shell reads <string> as a FILENAME, so an unterminated
        # quote returned rc=127 ("No such file") instead of rc=2 — the exact hole this
        # fix is meant to close. Stdin parses the text: rc 2 = syntax error, 127 = the
        # text references a missing file (a launch failure, not a parse error), 0 = ok.
        # No bare `bash` argv[0] fallback (guard-580): on win32 it resolves to the
        # System32 WSL launcher, which runs a DIFFERENT filesystem and can hang. The
        # fallbacks below return None (allow) when the explicit interpreter is absent,
        # which is the function's fail-open contract — a checker that cannot run must
        # never block a command. The real gate-execution path (line ~843) does the same
        # via {"shell": True} rather than a literal.
        if os.name == "posix":
            shell_exe = os.environ.get("MIND_SHELL") or "/bin/bash"
            if not os.path.exists(shell_exe):
                return None
            args = [shell_exe, "-n"]
        else:
            git_bash = _windows_git_bash()
            if not git_bash:
                return None
            args = [git_bash, "-n"]
        # subprocess.Popen, NOT subprocess.run, on purpose: the framework's tests
        # monkeypatch predicate.subprocess.run to count GATE-COMMAND executions
        # (test_predicate_command_cache.py and test_predicate_paid_probe_floor.py
        # assert len(calls) and exact argv lists). A static parse check must not ride
        # that seam: it would inflate the counts, inject `-n` into the recorded argvs,
        # and — because the fakes return a canned rc — a canned rc=2 could be misread
        # as a real syntax error and change the behavior under test. bash -n only
        # PARSES the text (never executes the command), so the suite's "nothing runs"
        # isolation still holds. Do not "simplify" this back to subprocess.run.
        proc = subprocess.Popen(args, cwd=str(PROJECT_ROOT), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            _, err = proc.communicate(input=command, timeout=timeout_s)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            return None
    except Exception:  # noqa: BLE001 - a checker that cannot run allows, never blocks
        return None
    if proc.returncode == 2:
        return _first_stderr_line(err) or "syntax error (bash -n exited rc=2, no detail)"
    return None


def _windows_git_bash() -> Optional[str]:
    """The Git Bash a Windows host runs a stored command under, or None to keep cmd.exe.

    `_runtime_bash.resolve_bash` prefers MIND_SHELL, then the Git `bin\\bash.exe`
    launcher, and ends in a bare `bash`. On Windows that last resort can be the System32
    WSL launcher, which runs the command in a different filesystem and hangs on a
    Windows-side script (guard-528), so only an absolute path outside System32 counts.
    The command reaches bash as one `-c` argument across the Windows argv layer; the
    classes that layer alters are listed in `_runtime_bash` (_win_arg_corrupts).
    """
    from _runtime_bash import resolve_bash
    exe = resolve_bash()
    return exe if os.path.isabs(exe) and "system32" not in exe.lower() else None


def _bash_run_args(run_command: str):
    """(args, kwargs) for subprocess.run that hand a stored command to bash, the shell it was
    written for: /bin/bash (or MIND_SHELL) on POSIX, Git Bash as one `-c` argument on Windows
    (g-115-11871; why: the comment in _eval_command_succeeds). With no bash it keeps the platform
    shell rather than raising. metric_threshold runs through it too: it still went to cmd.exe on
    Windows, which failed every quoted path (fresh-eyes review, 2026-12-06)."""
    if os.name == "posix":
        shell_exe = os.environ.get("MIND_SHELL") or "/bin/bash"
        return run_command, ({"shell": True, "executable": shell_exe} if os.path.exists(shell_exe) else {"shell": True})
    if os.name == "nt":
        git_bash = _windows_git_bash()
        if git_bash:
            args = [git_bash, "-c", run_command]
            # : _platform.sh exports MSYS_NO_PATHCONV=1, so predicate-eval and the selector pass it down.
            # Under it native python opens a gate's own /c/... directory as C:\c\..., and a fail-open gate passes.
            if "MSYS_NO_PATHCONV" not in os.environ:
                return args, {}
            return args, {"env": {k: v for k, v in os.environ.items() if k != "MSYS_NO_PATHCONV"}}
    return run_command, {"shell": True}


def _eval_command_succeeds(p: dict, *, read_cache: bool = True) -> PredicateResult:
    pid = p.get("id")
    command = p.get("command", "")
    timeout_s = min(int(p.get("timeout_seconds", DEFAULT_COMMAND_TIMEOUT)), MAX_COMMAND_TIMEOUT)

    # A handoff-watch wake ENDS this wait the way it ends an after_time wait (, third
    # occurrence of the HANDOFF MISSED (wait) class): wake() rewrites the stored wait with the wake
    # marker `anchor=<wake time>` + `delay_seconds=0`, but this evaluator never read those fields,
    # so the wait re-ran forever and its goal stayed hidden —  was invisible to every
    # worker at its own TURN through the selector's precondition gate. A parseable anchor with a
    # zero delay is the marker's signature (the same one after_time honors); a woken wait passes
    # here WITHOUT running its command — the wake already decided the wait is over.
    anchor_str = p.get("anchor")
    delay = p.get("delay_seconds")
    if isinstance(anchor_str, str) and anchor_str.strip():
        try:
            datetime.fromisoformat(anchor_str)
        except (ValueError, TypeError):
            pass
        else:
            if isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay == 0:
                return PredicateResult(
                    passed=True, type="command_succeeds", predicate_id=pid,
                    observed_value=0,
                    reason=f"woken by handoff-watch at {anchor_str} (delay_seconds=0); the wait is ended, the command is not run",
                )

    if not command:
        return _unevaluable("command_succeeds", pid, reason="missing command")

    if not _command_allowed(command):
        return _unevaluable("command_succeeds", pid,
                               reason=f"command not in allowlist (must start with one of: {ALLOWED_COMMAND_PREFIXES})")

    # : a command the shell cannot PARSE is not a measured gate. Before this
    # check an unterminated-quote command exited rc=2 and read as an ordinary failure
    # ("exit 2", evaluable=True, and CACHED), so a gate that could never open looked like
    # a world verdict and the recheck sweep / selector had no way to name it. Static
    # check of the predicate text, before any cache touch: not remembered, like a launch
    # failure — nothing ran. launch_failed stays True with evaluable=True, the same class
    # as rc 126/127: the flag is how a consumer tells "could not run" from "ran and read
    # below min"; the PERMANENT class stays for predicates that need EDITING by design.
    parse_err = syntax_error(command)
    if parse_err:
        return PredicateResult(False, "command_succeeds", pid, launch_failed=True,
                               observed_value=2,
                               reason=f"command cannot be parsed (bash -n): {parse_err}")

    raw_ttl = p.get("cache_ttl_minutes")
    ttl_s = 0.0
    if raw_ttl is not None:
        try:
            ttl_s = -1.0 if isinstance(raw_ttl, bool) else float(raw_ttl) * 60
        except (TypeError, ValueError):
            ttl_s = -1.0
        if not 0 <= ttl_s < float("inf"):  # negative, boolean, non-numeric, NaN or infinite
            return _unevaluable("command_succeeds", pid,
                                   reason=f"invalid cache_ttl_minutes: {raw_ttl!r} (need a finite number >= 0)")

    # A command the world registered as paid is never re-run inside its registry floor,
    # whatever cache_ttl_minutes says or omits (guard-7798, ). This is the one
    # seam every selector gate passes, so it also bounds a goal that never went through
    # the filing gate. It applies to the STORE as well as the read: a live re-check that
    # stored nothing is the stale-memo hole described above.
    ttl_note = f"ttl {raw_ttl}m"
    floor_s = _paid_probe_floor_seconds(command)
    if floor_s > ttl_s:
        ttl_s = floor_s
        ttl_note = f"ttl {floor_s / 60:g}m, paid-probe registry floor"

    # Keyed on command AND timeout: a timeout verdict depends on both. Goals that
    # share one command share one entry, which is the point.
    cache_key = f"{timeout_s}s|{command}"
    cache_path = _session_cache_path(COMMAND_CACHE_FILE) if ttl_s > 0 else None
    cache = _pr_cache_load(cache_path) if read_cache else {}
    entry = cache.get(cache_key)
    if isinstance(entry, dict):
        rc = entry.get("rc")
        try:
            age = (datetime.now() - datetime.fromisoformat(str(entry.get("checked_at")))).total_seconds()
        except (ValueError, TypeError):
            age = None
        # A future-dated entry (clock skew) is stale, never fresh: trusting it
        # would pin the verdict until the clock caught up.
        if (age is not None and 0 <= age <= ttl_s
                and isinstance(entry.get("reason"), str)
                and (rc is None or (isinstance(rc, int) and not isinstance(rc, bool)))):
            return PredicateResult(
                passed=(rc == 0), type="command_succeeds", predicate_id=pid,
                observed_value=rc,
                reason=f"{entry['reason']} (cached from {entry['checked_at']}, {ttl_note})",
                evaluated_at=str(entry["checked_at"]),
            )

    def _remember(rc: Optional[int], reason: str) -> None:
        _pr_cache_store(cache_path, cache_key,
                        {"rc": rc, "reason": reason,
                         "checked_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")})

    # Rewrite "bash world/X Y Z" -> "bash <quoted absolute WORLD_DIR/X> Y Z"
    # so WORLD_DIR paths containing spaces don't split under shell tokenisation.
    run_command = _resolve_run_command(command)

    # On POSIX, shell=True selects /bin/sh -- which is dash on Debian/Ubuntu,
    # where `source` is NOT a builtin. So the exact shape path-resolution.md
    # MANDATES for world scripts (`source core/scripts/_paths.sh && bash
    # "$WORLD_PATH/scripts/<name>.sh"`), which is also an explicit
    # ALLOWED_COMMAND_PREFIXES entry, dies rc=127 having run NOTHING -- a silent
    # instant false-negative that freezes every command-gated defer forever.
    # Measured on a fleet box 2026-09-05 (): `/bin/sh: 1: source: not found`.
    #  was filed as Windows-only; it reproduces identically on every
    # box where /bin/sh is not bash, i.e. the whole Linux fleet.
    # Name bash explicitly, preferring MIND_SHELL (world/conventions/
    # windows-shell-config.md, auto-set by _paths.sh).
    #
    # Windows (): the command goes to Git Bash as ONE `-c` argument, never
    # to cmd.exe. shell=True on Windows IS cmd.exe, which has no `source` builtin, no
    # `VAR=value cmd` prefix and no single quotes: it split a `|` inside '...' into a
    # pipeline and read `source` as an unknown command (an rc outside LAUNCH_FAILURE_RCS,
    # so no launch failure), so a Windows-hosted selector false-blocked commands written
    # for bash.
    # Measured 2026-11-25 over the stored corpus (422 command_succeeds incl. aliases + 3
    # metric_threshold): 218 of 425 commands use a shape cmd.exe parses differently (173
    # start with `source`, 40 hold a single-quoted | & < > ^), and none is a shape the
    # Windows argv layer alters in transit (_runtime_bash._win_arg_corrupts: 0 of 425).
    # guard-133 forbids shell=False for a script that runs the python3 shim FROM Python,
    # because CreateProcess cannot launch that extensionless wrapper or resolve `py`.
    # Here Python launches bash.exe, a real executable, and bash resolves the shim, the
    # shell it was written for. The environment is inherited, so a shim dir the caller
    # put on PATH is still there behind Git Bash's own dirs (guard-4445).
    # If bash is absent we fall back to the previous behaviour rather than
    # raising -- a missing interpreter must not be worse than the bug.
    run_args, run_kwargs = _bash_run_args(run_command)

    # run_with_tree_kill: on Windows the timeout must hold against Git Bash's own
    # descendants, or one hung gate holds the whole selection ().
    try:
        out = run_with_tree_kill(
            subprocess.run,
            run_args,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            timeout=timeout_s,
            **run_kwargs,
        )
        if out.returncode in LAUNCH_FAILURE_RCS:
            # Not remembered: nothing ran, so there is no verdict to reuse.
            return _launch_failure("command_succeeds", pid, out.returncode, out.stderr)
        passed = out.returncode == 0
        head = "" if passed else _stdout_head(out.stdout)
        res = PredicateResult(
            passed=passed,
            type="command_succeeds",
            predicate_id=pid,
            observed_value=out.returncode,
            reason=("ok" if passed else f"exit {out.returncode}" + (STDOUT_HEAD_MARK + head if head else "")),
        )
        _remember(out.returncode, res.reason)
        return res
    except subprocess.TimeoutExpired:
        res = PredicateResult(False, "command_succeeds", pid,
                              reason=f"timeout after {timeout_s}s")
        _remember(None, res.reason)
        return res
    except OSError as e:
        # Not remembered: nothing ran, so there is no verdict to reuse.
        return PredicateResult(False, "command_succeeds", pid, reason=str(e))


def _eval_goal_completed_after(p: dict) -> PredicateResult:
    pid = p.get("id")
    goal_id = p.get("goal_id", "")
    after_ref = p.get("after_ref", "")

    if not goal_id or not after_ref:
        return _unevaluable("goal_completed_after", pid,
                               reason="missing required field: goal_id and after_ref")

    cutoff = resolve_after_ref(after_ref)
    if cutoff is None:
        return _unevaluable("goal_completed_after", pid,
                               reason=f"unresolvable after_ref: {after_ref}")

    goal, disposition, disp_status = _resolve_goal_referent(goal_id)
    if goal is None and disposition == "evicted":
        # The referent COMPLETED and was then evicted from its aspiration
        # ( / guard-6762). The census is an id set with no instant
        # attached, so the >= cutoff comparison below cannot be made — and the
        # old behaviour (report "not found", passed=False) froze the dependent
        # goal FOREVER while reporting an ordinary not-yet. A prerequisite that
        # is done is done: PASS on the disposition, and say in the reason that
        # the instant is unavailable so no reader mistakes this for a measured
        # comparison. Any other terminal status is a decided NO, not a wait.
        if disp_status == "completed":
            return PredicateResult(
                True, "goal_completed_after", pid,
                observed_value={"disposition": "evicted", "status": disp_status,
                                "completed_at": None, "cutoff": cutoff.isoformat()},
                reason=(f"goal {goal_id} is evicted-completed (eviction census); "
                        "completion instant not recoverable from the census, so the "
                        "cutoff comparison was NOT made — passed on disposition"))
        return PredicateResult(
            False, "goal_completed_after", pid,
            observed_value={"disposition": "evicted", "status": disp_status},
            reason=(f"goal {goal_id} reached terminal status '{disp_status}' "
                    "(eviction census), not 'completed'"))
    if goal is None:
        # disposition == "unknown": no record in any queue and no census
        # tombstone. Nothing that happens in the world will make this resolve,
        # so it is UNEVALUABLE, not unmet — goal-selector then files it in its
        # PERMANENT class ("fix the predicate") instead of re-probing it every
        # 2h forever ( item 3; sibling branches above already do this).
        # WORDING IS A CONTRACT HERE, not prose (). gates/check_schema.py
        # classifies a check by SUBSTRING-matching this reason against its
        # SCHEMA_REASONS / WORK_STATE_REASONS lists, and "unresolvable" is a
        # SCHEMA reason — so an earlier draft saying "referent is unresolvable"
        # made the FILING-TIME gate refuse any precondition naming a goal not yet
        # filed, which is a legitimate forward reference and the load-bearing
        # `ok` case of test_check_schema_gate. The two consumers ask different
        # questions and both answers must stay right: filing-time = well-formed,
        # ALLOW; selection-time = evaluable=False, PERMANENT class. Keep this
        # string clear of every SCHEMA_REASONS substring, and judge any rewording
        # in check_schema.py's lists (test_check_schema_reason_coverage pins it).
        return _unevaluable("goal_completed_after", pid,
                            observed_value={"disposition": "unknown"},
                            reason=(f"goal {goal_id} has no record in any queue and "
                                    "no eviction-census entry — the referent cannot "
                                    "be resolved here"))

    # : a recurring goal's lastAchievedAt is ALSO stamped when the precondition sweep
    # SHELVES it (its disambiguator: lastAchievedAt == last_shelved_at). A shelve is not a
    # completion, so a prerequisite whose newest event is a shelve is refused (the safe
    # direction: closing an outcome against work that never ran is the worse error).
    _shelved = goal.get("last_shelved_at")
    if _shelved and str(goal.get("lastAchievedAt") or "") == str(_shelved) and (
            goal.get("recurring") or not goal.get("completed_date")):
        return PredicateResult(False, "goal_completed_after", pid,
                               observed_value={"status": goal.get("status"),
                                               "last_shelved_at": str(_shelved)},
                               reason=f"goal {goal_id} was shelved, not achieved "
                                      "(lastAchievedAt equals last_shelved_at)")

    # Priority (): completed_at is the real completion instant the store
    # records; it wins whenever present. Only fall back to completed_date (non-
    # recurring) / lastAchievedAt (recurring) when completed_at is absent. The old
    # code read completed_date first, so a goal with both fields read the date-only
    # value and the end-of-day extension below inflated its observed instant by up
    # to ~24h, opening a gate before the goal actually completed.
    completed_ts_str = goal.get("completed_at") or goal.get("completed_date") or goal.get("lastAchievedAt")
    if not completed_ts_str:
        return PredicateResult(False, "goal_completed_after", pid,
                               observed_value={"status": goal.get("status")},
                               reason=f"goal {goal_id} has no completion timestamp")

    ts_str = str(completed_ts_str)
    try:
        parsed = datetime.fromisoformat(ts_str)
    except (ValueError, TypeError):
        return PredicateResult(False, "goal_completed_after", pid,
                               reason=f"unparseable completion timestamp: {completed_ts_str}")
    # FIX 1 ( / rb-4371): a DATE-ONLY completed_date ('2026-07-19',
    # ~95% of the store) parses to midnight, so an intra-day same-day cutoff
    # spuriously FAILS the >= below even though the goal provably completed by
    # that day's end. Extend a date-only value to end-of-day (23:59:59) — the
    # latest instant it could have completed — before comparison. This now applies
    # only to the date-only FALLBACK: a present completed_at is a real instant and
    # is never extended (). Stays NAIVE local per guard-982.
    if len(ts_str) == 10 and "T" not in ts_str and ":" not in ts_str:
        parsed = parsed.replace(hour=23, minute=59, second=59)
    completed_ts = _to_local_naive(parsed)

    passed = completed_ts.timestamp() >= (cutoff.timestamp() - CLOCK_SKEW_GRACE_SECONDS)
    return PredicateResult(
        passed=passed,
        type="goal_completed_after",
        predicate_id=pid,
        observed_value={"completed_at": completed_ts.isoformat(), "cutoff": cutoff.isoformat(),
                        "status": goal.get("status")},
        reason=("ok" if passed else
                f"completed at {completed_ts.isoformat()}, needs >= {cutoff.isoformat()}"),
    )


def _eval_file_check(p: dict) -> PredicateResult:
    pid = p.get("id")
    path_pattern = p.get("path", "")
    min_count = int(p.get("min_count", 1))
    condition = p.get("condition", "exists")

    if not path_pattern:
        return _unevaluable("file_check", pid, reason="missing required field: path")
    if condition not in ("exists", "not_exists"):
        return _unevaluable("file_check", pid,
                               reason=f"unsupported condition '{condition}' (expected exists|not_exists)")

    abs_pattern = str(resolve_file_path(path_pattern))
    matches = glob.glob(abs_pattern)
    count = len(matches)

    if condition == "exists":
        passed = count >= min_count
        reason = "ok" if passed else f"found {count}, need {min_count}"
    else:  # not_exists
        passed = count == 0
        reason = "ok" if passed else f"found {count} matches (expected 0)"

    return PredicateResult(passed=passed, type="file_check", predicate_id=pid,
                           observed_value={"matches": count}, reason=reason)


def _eval_metric_threshold(p: dict) -> PredicateResult:
    """Run allowlisted script, extract integer count from stdout, compare to min/max.

    Extract modes:
      stdout_int   — parse first integer from stdout (tolerates trailing text)
      exact_int    — stdout is one integer and nothing else, at exit 0; anything else is no reading
                     (a risk line's default: an error text that holds a number is not a measurement)
      json_length  — stdout is a JSON array; observed_value = len(array)
      exit_code    — observed_value = script exit code
    """
    pid = p.get("id")
    command = p.get("command", "")
    extract = p.get("extract", "stdout_int")
    timeout_s = min(int(p.get("timeout_seconds", DEFAULT_COMMAND_TIMEOUT)), MAX_COMMAND_TIMEOUT)

    min_val = p.get("min")
    max_val = p.get("max")
    if min_val is None and max_val is None:
        return _unevaluable("metric_threshold", pid,
                               reason="must specify at least one of min, max")
    if not command:
        return _unevaluable("metric_threshold", pid, reason="missing command")
    if not _command_allowed(command):
        return _unevaluable("metric_threshold", pid,
                               reason=f"command not in allowlist (must start with one of: {ALLOWED_COMMAND_PREFIXES})")
    if extract not in ("stdout_int", "exact_int", "json_length", "exit_code"):
        return _unevaluable("metric_threshold", pid,
                               reason=f"unsupported extract mode '{extract}' (expected stdout_int|exact_int|json_length|exit_code)")

    run_command = _resolve_run_command(command)
    run_args, run_kwargs = _bash_run_args(run_command)

    try:
        out = run_with_tree_kill(subprocess.run, run_args, cwd=str(PROJECT_ROOT),
                                 capture_output=True, timeout=timeout_s, **run_kwargs)
    except subprocess.TimeoutExpired:
        return PredicateResult(False, "metric_threshold", pid, reason=f"timeout after {timeout_s}s")
    except OSError as e:
        return PredicateResult(False, "metric_threshold", pid, reason=str(e))

    # Before any extractor: rc 127 under extract=exit_code would otherwise read as the VALUE 127.
    if out.returncode in LAUNCH_FAILURE_RCS:
        return _launch_failure("metric_threshold", pid, out.returncode, out.stderr)

    try:
        stdout_text = out.stdout.decode("utf-8", errors="replace").strip()
    except Exception:
        stdout_text = ""

    value: Optional[int] = None
    if extract == "stdout_int":
        import re
        m = re.search(r"-?\d+", stdout_text)
        if m:
            try: value = int(m.group(0))
            except ValueError: value = None
    elif extract == "exact_int":
        if out.returncode == 0 and stdout_text.lstrip("-").isdecimal():
            try: value = int(stdout_text)
            except ValueError: value = None
    elif extract == "json_length":
        try:
            parsed = json.loads(stdout_text) if stdout_text else []
            if isinstance(parsed, list):
                value = len(parsed)
            elif isinstance(parsed, dict):
                value = len(parsed)
            else:
                return PredicateResult(False, "metric_threshold", pid,
                                       reason=f"json_length expects array/object, got {type(parsed).__name__}")
        except json.JSONDecodeError as e:
            return PredicateResult(False, "metric_threshold", pid,
                                   reason=f"json_length parse error: {e}")
    elif extract == "exit_code":
        value = out.returncode

    if value is None:
        # A command that exited non-zero and printed nothing countable crashed: say so, with the
        # rc and its first stderr line, instead of reading like a measured absence ().
        if out.returncode != 0:
            detail = _first_stderr_line(out.stderr)
            return PredicateResult(False, "metric_threshold", pid,
                                   reason=f"command exited rc={out.returncode} and printed no integer via '{extract}'"
                                          + (f": {detail}" if detail else ""))
        return PredicateResult(False, "metric_threshold", pid,
                               reason=f"could not extract integer via '{extract}' from stdout")

    checks = []
    if min_val is not None:
        checks.append(value >= int(min_val))
    if max_val is not None:
        checks.append(value <= int(max_val))
    passed = all(checks)

    bounds = []
    if min_val is not None: bounds.append(f">={min_val}")
    if max_val is not None: bounds.append(f"<={max_val}")
    reason = "ok" if passed else f"value {value} failed {' AND '.join(bounds)}"

    return PredicateResult(passed=passed, type="metric_threshold", predicate_id=pid,
                           observed_value=value, reason=reason)


def _eval_after_time(p: dict) -> PredicateResult:
    pid = p.get("id")
    anchor_str = p.get("anchor")
    delay = p.get("delay_seconds")
    if not isinstance(anchor_str, str) or not anchor_str:
        return _unevaluable("after_time", pid, reason="missing anchor (ISO timestamp)")
    if not isinstance(delay, (int, float)) or delay < 0:
        return _unevaluable("after_time", pid, reason="missing or invalid delay_seconds (non-negative number)")
    try:
        anchor = _to_local_naive(datetime.fromisoformat(anchor_str))
    except (ValueError, TypeError) as e:
        return _unevaluable("after_time", pid, reason=f"invalid anchor: {e}")
    now = datetime.now()
    available_at = datetime.fromtimestamp(anchor.timestamp() + float(delay))
    passed = now.timestamp() >= available_at.timestamp() - CLOCK_SKEW_GRACE_SECONDS
    return PredicateResult(passed=passed, type="after_time", predicate_id=pid,
                           observed_value=now.strftime("%Y-%m-%dT%H:%M:%S"),
                           reason=("ok" if passed else
                                   f"available_at={available_at.strftime('%Y-%m-%dT%H:%M:%S')} > now"))


def _eval_host_is(p: dict) -> PredicateResult:
    """Pass only on the box named by `host` ().

    A goal whose remedy can run on ONE machine (a git or disk repair) names that
    machine here, so the selector offers it to a Body on that box and to no other.
    `intended_agent` cannot do this: it names the AGENT, and one agent runs Bodies
    on many boxes.

    Box identity is the fleet SSOT `_session_telemetry._machine_id()` (MACHINE_ID,
    else the hostname), which the watchdog's `_box_id()` stamps into a box-scoped
    filing. The pin ALSO passes on this process's hostname, because MACHINE_ID is
    an env var and one box runs processes with and without it (the daemon spawn
    scrubs it, _daemon_env_scrub.sh). A pin filed where it was unset names the
    hostname, a selector where it is set reads the configured name, and a
    one-signal compare would then hide the goal on every box, its own included
    (guard-5057). platform-check.sh --machine matches either signal for the same
    reason. Case is ignored: hostnames are case-insensitive.

    A mismatch is a MEASUREMENT of this box (`evaluable` stays True): the same
    predicate passes on the pinned box, so it is not a permanent gate fleet-wide.
    """
    pid = p.get("id")
    host = p.get("host")
    if not isinstance(host, str) or not host.strip():
        return _unevaluable("host_is", pid, reason="missing required field: host")
    from _session_telemetry import _machine_id
    here = _machine_id().strip()
    want = host.strip().lower()
    if here.lower() == want:
        return PredicateResult(passed=True, type="host_is", predicate_id=pid,
                               observed_value=here, reason="ok")
    try:  # the same call _machine_id() falls back to, handled the same way
        node = socket.gethostname().strip()
    except Exception:
        node = ""
    if node.lower() == want:
        return PredicateResult(passed=True, type="host_is", predicate_id=pid,
                               observed_value=node,
                               reason=f"ok: the pin names this box's hostname; MACHINE_ID reads {here!r}")
    return PredicateResult(passed=False, type="host_is", predicate_id=pid,
                           observed_value=here,
                           reason=(f"host mismatch: this box is {here!r} (hostname {node!r}), "
                                   f"pin names {host.strip()!r}"))


def _eval_vcs_commits_since(p: dict) -> PredicateResult:
    """Pass when `repo` has >= min_count commits committed strictly after a
    cutoff timestamp. The cutoff comes from EITHER `since_goal_last_achieved`
    (a goal_id whose lastAchievedAt/completed_date is the cutoff — the
    event-gate form) OR `after_ref` (git:/iso:/file: grammar).

    Event-gate semantics (the streak-contraction-artifact fix, g-115-1383):
    a recurring review goal wires `since_goal_last_achieved: <its own goal_id>`
    so it fires only when its lane repo received NEW commits since the goal
    last ran. After it runs, lastAchievedAt advances past the triggering
    commit, so the next eval sees zero new commits and the selector filters
    the goal until the next commit — replacing the time proxy that produced
    repeated manual interval rebases (g-001-241 / g-001-243).

    No clock-skew grace is applied (contrast file_exists_after): the commit
    date and lastAchievedAt are written by the SAME local clock, and a grace
    window would re-count the triggering commit on the next pass, re-creating
    the very re-fire artifact this predicate eliminates. Comparison is strict
    (commit_date > cutoff).

    Optional `paths` (str or list) is a git pathspec scoping the count to code
    files, excluding per-iteration agent-state churn (agents/**) that would
    otherwise keep the gate permanently open. Optional `author` / `grep` map
    to `git log --author` / `--grep`.
    """
    pid = p.get("id")
    min_count = int(p.get("min_count", 1))
    repo = p.get("repo") or str(PROJECT_ROOT)
    repo_path = Path(repo) if os.path.isabs(str(repo)) else (PROJECT_ROOT / str(repo))

    # Resolve cutoff: since_goal_last_achieved (event-gate) takes precedence.
    since_goal = p.get("since_goal_last_achieved")
    after_ref = p.get("after_ref")
    if since_goal:
        rec, disposition, _disp_status = _resolve_goal_referent(str(since_goal))
        if rec is None:
            # This branch needs the referent's TIMESTAMP as its cutoff, and an
            # evicted goal has none to give (the census is an id set). So both
            # "evicted" and "unknown" are unevaluable HERE, even though the
            # sibling above can decide "evicted" on disposition alone — the two
            # branches differ because one compares against an instant and the
            # other only asks whether the prerequisite is done ().
            return _unevaluable(
                "vcs_commits_since", pid,
                observed_value={"disposition": disposition},
                reason=(f"since_goal_last_achieved goal {since_goal} is "
                        f"{disposition} — no lastAchievedAt/completed_date is "
                        "recoverable, so no cutoff can be computed"))
        ts_str = rec.get("lastAchievedAt") or rec.get("completed_date")
        if not ts_str:
            return PredicateResult(False, "vcs_commits_since", pid,
                                   observed_value={"status": rec.get("status")},
                                   reason=f"goal {since_goal} has no lastAchievedAt/completed_date")
        try:
            cutoff = _to_local_naive(datetime.fromisoformat(str(ts_str)))
        except (ValueError, TypeError):
            return PredicateResult(False, "vcs_commits_since", pid,
                                   reason=f"unparseable lastAchievedAt: {ts_str}")
    elif after_ref:
        cutoff = resolve_after_ref(after_ref)
        if cutoff is None:
            return _unevaluable("vcs_commits_since", pid,
                                   reason=f"unresolvable after_ref: {after_ref}")
    else:
        return _unevaluable("vcs_commits_since", pid,
                               reason="must specify since_goal_last_achieved or after_ref")

    cmd = ["git", "-C", str(repo_path), "log", "--format=%cI"]
    author = p.get("author")
    if author:
        cmd += ["--author", str(author)]
    grep = p.get("grep")
    if grep:
        cmd += ["--grep", str(grep)]
    paths = p.get("paths")
    if paths:
        if isinstance(paths, str):
            paths = [paths]
        cmd += ["--"] + [str(x) for x in paths]

    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except (subprocess.TimeoutExpired, OSError) as e:
        return PredicateResult(False, "vcs_commits_since", pid,
                               reason=f"git invocation failed: {type(e).__name__}: {e}")
    if out.returncode != 0:
        return PredicateResult(False, "vcs_commits_since", pid,
                               reason=f"git log rc={out.returncode} for repo {repo_path} (not a repo?)")

    cutoff_ts = cutoff.timestamp()
    count = 0
    for line in out.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            cdt = _to_local_naive(datetime.fromisoformat(line))
        except (ValueError, TypeError):
            continue
        if cdt.timestamp() > cutoff_ts:   # STRICT — no grace window (see docstring)
            count += 1

    passed = count >= min_count
    return PredicateResult(
        passed=passed,
        type="vcs_commits_since",
        predicate_id=pid,
        observed_value={"commits_since": count, "cutoff": cutoff.isoformat(), "repo": str(repo_path)},
        reason=("ok" if passed else
                f"{count} commits since {cutoff.isoformat()} (need {min_count})"),
    )


def _session_cache_path(filename: str) -> Optional[Path]:
    """Per-agent session cache file. None when no agent bound (the predicate
    still evaluates live — just uncached).

    g-115-15747: under an explicit probe (`MIND_GOAL_SELECTOR_PROBE=1`) this
    returns None for ANY bound agent, not just an unbound one. Both predicate
    caches — command-result-cache.json (the `_eval_command_succeeds` memo) and
    pr-merge-state-cache.json (`_pr_cache_path`) — resolve their path through
    this one function, so returning None here suppresses every cache WRITE and
    its READ in one place: a probe always evaluates live and never mutates the
    probed agent's session. Without this, a fleet-vantage probe of a resident
    agent populated its command-result cache as a side effect of measuring it
    (the cache was never guarded; only the four session-write sites were).
    """
    if os.environ.get("MIND_GOAL_SELECTOR_PROBE") == "1":
        return None
    agent = os.environ.get("MIND_AGENT", "").strip()
    if not agent:
        return None
    d = _agent_dir(agent) / "session"
    return d / filename if d.is_dir() else None


def _pr_cache_path() -> Optional[Path]:
    """Per-agent session cache for pr_merged probes."""
    return _session_cache_path("pr-merge-state-cache.json")


def _pr_cache_load(path: Optional[Path]) -> dict:
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _pr_cache_store(path: Optional[Path], key: str, entry: dict) -> None:
    """Merge ONE entry into a session cache file and swap the file in whole.

    The file is re-read here, just before the write, and only `key` changes, so
    an entry a concurrent evaluator saved while this one's command ran survives;
    saving the snapshot loaded before the command dropped it (measured
    2026-10-28: two overlapping evaluations kept 1 of 2 entries). The temp file
    is fsynced before the rename (guard-1179) and swapped in with os.replace, so
    a reader never parses a partial file (the in-place write this replaced did,
    on 100 of 930 concurrent loads); one that cannot open it mid-swap gets a miss.

    Only a MISSING file starts empty, and a corrupt one is rebuilt. A re-read
    that fails skips the write: on Windows the open can raise PermissionError
    during a concurrent swap, and storing over that as if empty replaced every
    other entry with this one (rb-9213). The cache is an optimization, so a
    skipped write, an os.replace refused because a reader holds the file, or an
    entry lost to a store interleaving with this one costs one re-run and never
    fails the predicate.
    """
    if path is None:
        return
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        cache = {}
    except OSError:
        return  # could not read, not absent: never overwrite it
    except ValueError:
        cache = {}  # corrupt: rebuild
    if not isinstance(cache, dict):
        cache = {}
    cache[key] = entry
    tmp = None
    try:
        text = json.dumps(cache, indent=1)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def probe_pr_state(repo: str, pr: int) -> str:
    """One `gh pr view` read of a pull request's state: MERGED, OPEN or CLOSED. Raises on any failure."""
    out = subprocess.run(
        ["gh", "pr", "view", str(pr), "--repo", repo, "--json", "state"],
        capture_output=True, text=True, timeout=15,
    )
    if out.returncode != 0:
        raise OSError(f"gh rc={out.returncode}: {out.stderr.strip()[:120]}")
    state = str(json.loads(out.stdout).get("state", "")).upper()
    if state not in ("MERGED", "OPEN", "CLOSED"):
        raise ValueError(f"unexpected PR state {state!r}")
    return state


# `gh pr list --state closed` lists the merged ones too, so CLOSED (without merge) leaves them out by search.
_PR_LIST_ARGS = {"OPEN": ["--state", "open"], "MERGED": ["--state", "merged"],
                 "CLOSED": ["--state", "closed", "--search", "is:unmerged"]}


def listed_pr_numbers(repo: str, state: str) -> list:
    """The number of one pull request of `repo` that GitHub lists in `state` (OPEN, MERGED or CLOSED), as a list (empty
    when it has none). Raises on any failure."""
    out = subprocess.run(
        ["gh", "pr", "list", "--repo", repo, *_PR_LIST_ARGS[state], "--limit", "1", "--json", "number"],
        capture_output=True, text=True, timeout=15,
    )
    if out.returncode != 0:
        raise OSError(f"gh rc={out.returncode}: {out.stderr.strip()[:120]}")
    return [int(row["number"]) for row in json.loads(out.stdout)]


def _eval_pr_merged(p: dict) -> PredicateResult:
    """Pass when GitHub PR `pr` in `repo` (owner/name) is MERGED.

    Branch-per-goal estates (g-115-2593 / rb-3995): a foundation goal is
    marked completed when its code lands on its OWN branch, so plain
    blocked_by-on-completion reads the dependency as satisfied while the
    substrate is still off-main. Stacked goals carry this predicate (WITHOUT
    selector_skip) so the selector keeps them out of candidates until the
    foundation PR actually merges; precondition-defer-recheck + the pre-claim
    re-check then resurface them automatically post-merge.

    States: MERGED -> pass (cached terminally). OPEN -> fail, re-probed after
    `cache_ttl_minutes` (default 30). CLOSED-unmerged -> fail with an
    abandoned-foundation warning (cached 24h — long enough to stop probe spam,
    short enough that a reopened PR recovers within a day).

    Probe: `gh pr view <pr> --repo <repo> --json state` (15s timeout). On
    probe failure a stale cache entry is trusted (grace); with no cache the
    predicate fails closed per library convention — the goal stays gated
    until a gh-capable evaluation observes the merge.
    """
    pid = p.get("id")

    # A handoff-watch wake ENDS this wait the way it ends a command_succeeds or
    # after_time wait (, the fourth occurrence of the HANDOFF MISSED
    # (wait) class): wake() rewrites the stored wait with the wake marker
    # `anchor=<wake time>` + `delay_seconds=0`, but this evaluator never read
    # those fields, so the wait re-probed forever and its goal stayed hidden at
    # its own TURN even after the wake ended the wait. A parseable anchor with a
    # zero delay is the marker's signature (the same one command_succeeds honors
    # since ); a woken wait passes here WITHOUT probing gh — the wake
    # already decided the wait is over.
    anchor_str = p.get("anchor")
    delay = p.get("delay_seconds")
    if isinstance(anchor_str, str) and anchor_str.strip():
        try:
            datetime.fromisoformat(anchor_str)
        except (ValueError, TypeError):
            pass
        else:
            if isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay == 0:
                return PredicateResult(
                    passed=True, type="pr_merged", predicate_id=pid,
                    observed_value=0,
                    reason=f"woken by handoff-watch at {anchor_str} (delay_seconds=0); the wait is ended, the PR is not probed",
                )

    repo = p.get("repo")
    pr = p.get("pr")
    if not isinstance(repo, str) or "/" not in repo:
        return _unevaluable("pr_merged", pid,
                               reason="missing/invalid repo (need owner/name)")
    if not isinstance(pr, int) or isinstance(pr, bool) or pr <= 0:
        return _unevaluable("pr_merged", pid,
                               reason="missing/invalid pr (need positive int)")
    ttl_open = float(p.get("cache_ttl_minutes", 30)) * 60
    ttl_closed = 24 * 3600
    key = f"{repo}#{pr}"
    now = datetime.now()

    cache_path = _pr_cache_path()
    cache = _pr_cache_load(cache_path)
    entry = cache.get(key)

    def _verdict(state: str, source: str) -> PredicateResult:
        if state == "MERGED":
            return PredicateResult(True, "pr_merged", pid,
                                   observed_value={"state": state, "source": source},
                                   reason="ok")
        if state == "CLOSED":
            return PredicateResult(False, "pr_merged", pid,
                                   observed_value={"state": state, "source": source},
                                   reason=(f"PR {key} CLOSED without merge — foundation "
                                           "abandoned; re-plan the dependency"))
        return PredicateResult(False, "pr_merged", pid,
                               observed_value={"state": state, "source": source},
                               reason=f"PR {key} still {state} (not merged)")

    if isinstance(entry, dict) and entry.get("state") in ("MERGED", "OPEN", "CLOSED"):
        state = entry["state"]
        try:
            age = (now - datetime.fromisoformat(str(entry.get("checked_at")))).total_seconds()
        except (ValueError, TypeError):
            age = None
        fresh = (state == "MERGED"
                 or (age is not None and state == "OPEN" and age <= ttl_open)
                 or (age is not None and state == "CLOSED" and age <= ttl_closed))
        if fresh:
            return _verdict(state, "cache")

    try:
        state = probe_pr_state(repo, pr)
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        if isinstance(entry, dict) and entry.get("state") in ("MERGED", "OPEN", "CLOSED"):
            # Stale-cache grace: a failed probe trusts the last observation
            # rather than flapping. Direction is safe either way — worst case
            # the goal stays gated (OPEN) or surfaces (MERGED) one TTL late.
            return _verdict(entry["state"], "stale-cache")
        return PredicateResult(False, "pr_merged", pid,
                               reason=f"gh probe failed, no cache: {type(e).__name__}: {e}")

    _pr_cache_store(cache_path, key,
                    {"state": state, "checked_at": now.strftime("%Y-%m-%dT%H:%M:%S")})
    return _verdict(state, "probe")


def _eval_pr_ready(p: dict) -> PredicateResult:
    """Pass when GitHub PR `pr` in `repo` (owner/name) is READY: not a draft.

    The sibling of pr_merged for a wait that ends when a PR is marked ready for
    review rather than when it merges (g-115-15735: g-363-292 waited on PR 539
    leaving draft with a bare `gh pr view` command_succeeds, which the command
    allowlist refuses, so the selector read NOT EVALUABLE (PERMANENT) on every
    pass and the goal could not clear itself).

    States: isDraft false with state OPEN -> pass. MERGED -> pass (cached
    terminally: a merged PR is past ready and never returns to draft). OPEN and
    still a draft -> fail, re-probed after `cache_ttl_minutes` (default 30).
    CLOSED-unmerged -> fail with an abandoned warning (cached 24h).

    Probe: `gh pr view <pr> --repo <repo> --json state,isDraft` (15s timeout),
    cached per agent beside pr_merged's entries under the key
    `owner/name#pr#ready`. A failed READ is a transient measurement failure, so
    it stays evaluable=True like pr_merged's: a stale cache entry is trusted,
    and with none the predicate fails closed until a gh-capable evaluation
    reads the PR. Only a malformed predicate (static validation, no world
    measurement) is evaluable=False.
    """
    pid = p.get("id")

    # A handoff-watch wake ENDS this wait the way it ends command_succeeds,
    # after_time, and pr_merged (): wake() rewrites the stored wait
    # with the wake marker `anchor=<wake time>` + `delay_seconds=0`. A parseable
    # anchor with a zero delay is the marker's signature; a woken wait passes
    # here WITHOUT probing gh.
    anchor_str = p.get("anchor")
    delay = p.get("delay_seconds")
    if isinstance(anchor_str, str) and anchor_str.strip():
        try:
            datetime.fromisoformat(anchor_str)
        except (ValueError, TypeError):
            pass
        else:
            if isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay == 0:
                return PredicateResult(
                    passed=True, type="pr_ready", predicate_id=pid,
                    observed_value=0,
                    reason=f"woken by handoff-watch at {anchor_str} (delay_seconds=0); the wait is ended, the PR is not probed",
                )

    repo = p.get("repo")
    pr = p.get("pr")
    if not isinstance(repo, str) or "/" not in repo:
        return _unevaluable("pr_ready", pid,
                               reason="missing/invalid repo (need owner/name)")
    if not isinstance(pr, int) or isinstance(pr, bool) or pr <= 0:
        return _unevaluable("pr_ready", pid,
                               reason="missing/invalid pr (need positive int)")
    ttl_open = float(p.get("cache_ttl_minutes", 30)) * 60
    ttl_closed = 24 * 3600
    key = f"{repo}#{pr}#ready"
    now = datetime.now()

    cache_path = _pr_cache_path()
    cache = _pr_cache_load(cache_path)
    entry = cache.get(key)

    def _valid(e: Any) -> bool:
        return (isinstance(e, dict) and e.get("state") in ("MERGED", "OPEN", "CLOSED")
                and isinstance(e.get("is_draft"), bool))

    def _verdict(state: str, is_draft: bool, source: str) -> PredicateResult:
        observed = {"state": state, "is_draft": is_draft, "source": source}
        if state == "MERGED" or (state == "OPEN" and not is_draft):
            return PredicateResult(True, "pr_ready", pid, observed_value=observed,
                                   reason="ok")
        if state == "CLOSED":
            return PredicateResult(False, "pr_ready", pid, observed_value=observed,
                                   reason=f"PR {key} CLOSED without merge — it will not "
                                          "be marked ready; re-plan the wait")
        return PredicateResult(False, "pr_ready", pid, observed_value=observed,
                               reason=f"PR {key} still a draft (not ready)")

    if _valid(entry):
        try:
            age = (now - datetime.fromisoformat(str(entry.get("checked_at")))).total_seconds()
        except (ValueError, TypeError):
            age = None
        fresh = (entry["state"] == "MERGED"
                 or (age is not None and entry["state"] == "OPEN" and age <= ttl_open)
                 or (age is not None and entry["state"] == "CLOSED" and age <= ttl_closed))
        if fresh:
            return _verdict(entry["state"], entry["is_draft"], "cache")

    try:
        out = subprocess.run(
            ["gh", "pr", "view", str(pr), "--repo", repo, "--json", "state,isDraft"],
            capture_output=True, text=True, timeout=15,
        )
        if out.returncode != 0:
            raise OSError(f"gh rc={out.returncode}: {out.stderr.strip()[:120]}")
        data = json.loads(out.stdout)
        state = str(data.get("state", "")).upper()
        is_draft = data.get("isDraft")
        if state not in ("MERGED", "OPEN", "CLOSED"):
            raise ValueError(f"unexpected PR state {state!r}")
        if not isinstance(is_draft, bool):
            raise ValueError(f"unexpected isDraft {is_draft!r}")
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        if _valid(entry):
            # Stale-cache grace, as pr_merged: a failed probe trusts the last
            # observation rather than flapping.
            return _verdict(entry["state"], entry["is_draft"], "stale-cache")
        return PredicateResult(False, "pr_ready", pid,
                               reason=f"gh probe failed, no cache: {type(e).__name__}: {e}")

    _pr_cache_store(cache_path, key,
                    {"state": state, "is_draft": is_draft,
                     "checked_at": now.strftime("%Y-%m-%dT%H:%M:%S")})
    return _verdict(state, is_draft, "probe")


def _close_review_queue():
    """close-review-queue.py, loaded once by path (hyphenated name), the way the selector
    and the drain load it; it owns `answers` and loads the gate that reads verdicts."""
    crq = sys.modules.get("close_review_queue")
    if crq is None:
        spec = importlib.util.spec_from_file_location(
            "close_review_queue", Path(__file__).resolve().parent / "close-review-queue.py")
        crq = importlib.util.module_from_spec(spec)
        sys.modules["close_review_queue"] = crq
        try:
            spec.loader.exec_module(crq)
        except BaseException:
            sys.modules.pop("close_review_queue", None)
            raise
    return crq


def _eval_review_verdict(p: dict) -> PredicateResult:
    """A wait for a close-review verdict on `goal_id` ().

    Passes once that goal's CURRENT verdict was written at or after `since`, APPROVE and
    REJECT alike: an APPROVE lets the close through, and a REJECT has to return the goal
    for rework. A hand-written script that opened only on an APPROVE held rejected goals
    out of every walk for hours. The ledger is read from the store of record, because a
    reviewer on another box wrote it and this box's mirror may not hold it yet."""
    pid = p.get("id")
    goal_id = str(p.get("goal_id") or "").strip()
    if not goal_id:
        return _unevaluable("review_verdict", pid, reason="missing required field: goal_id")
    since = p.get("since") or p.get("stored_at")
    queue = _close_review_queue()
    gate = queue._gate()
    path = gate.verdict_path(goal_id)
    seen = {"goal_id": goal_id, "since": since, "verdict": None}

    def _held(reason, **extra):
        return PredicateResult(passed=False, type="review_verdict", predicate_id=pid,
                               observed_value={**seen, **extra}, reason=reason)

    if path is None:
        return _held("no world directory to read a verdict from")
    try:
        from storage_backend import get_backend
        current = gate.newest_verdict(
            json.loads(get_backend().read_authoritative_bytes(path).decode("utf-8")))
    except FileNotFoundError:
        current = None
    except Exception as e:
        # A ledger this box cannot read is a transient world, so the predicate stays
        # evaluable; the error rides observed_value, never the reason (guard-3296).
        return _held("verdict ledger unreadable", error=f"{type(e).__name__}: {e}")
    if not isinstance(current, dict):
        return _held("no close-review verdict on file yet")
    seen.update({k: current.get(k) for k in ("verdict", "reviewed_at", "reviewer")})
    who = f"{current.get('verdict')} by {current.get('reviewer')} at {current.get('reviewed_at')}"
    if not queue.answers(current, since):
        return _held(f"newest verdict {who} does not answer a wait since {since}")
    return PredicateResult(passed=True, type="review_verdict", predicate_id=pid,
                           observed_value=seen, reason=f"ok: {who} answers the wait since {since}")


def _eval_not_machine_checkable(p: dict) -> PredicateResult:
    """An author's explicit 'this needs a human/LLM to judge' ().

    Returns passed=True so a single honest declaration cannot make a goal
    permanently uncloseable — that failure mode (unknown type -> passed=False,
    all_passed=all(...)) is precisely what drove authors to fake a checkable
    type in the first place. The truth is carried in observed_value, not hidden:
    `machine_checkable: False` says plainly that NOTHING was verified here and
    the LLM verify phase still owes the real work. Consumers MUST surface it
    rather than count it as evidence — a caller reading only `passed` is no
    worse off than today, and one reading observed_value learns it must
    escalate."""
    return PredicateResult(
        passed=True,
        type="not_machine_checkable",
        predicate_id=p.get("id"),
        observed_value={"machine_checkable": False,
                        "requires_llm_verification": True,
                        "declared_as": p.get("_aliased_from", p.get("type"))},
        reason="declared not machine-checkable — LLM verify phase owes this one",
    )


PREDICATE_TYPES: Dict[str, Callable[[dict], PredicateResult]] = {
    "file_exists_after":    _eval_file_exists_after,
    "command_succeeds":     _eval_command_succeeds,
    "goal_completed_after": _eval_goal_completed_after,
    "file_check":           _eval_file_check,
    "metric_threshold":     _eval_metric_threshold,
    "after_time":           _eval_after_time,
    "vcs_commits_since":    _eval_vcs_commits_since,
    "pr_merged":            _eval_pr_merged,
    "pr_ready":             _eval_pr_ready,
    "host_is":              _eval_host_is,
    "review_verdict":       _eval_review_verdict,
    "not_machine_checkable": _eval_not_machine_checkable,
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def evaluate(predicate: dict, *, command_cache: bool = True) -> PredicateResult:
    """Evaluate one structured precondition. Never raises.

    command_cache=False runs a command_succeeds predicate live even when it sets
    cache_ttl_minutes: the cached verdict is not read, but the fresh result is
    still stored, so the next cached read sees it. For callers that must measure
    NOW rather than reuse a verdict from before selection or before the work
    (g-374-920): the pre-claim re-check and verification."""
    if not isinstance(predicate, dict):
        return _unevaluable("invalid", None,
                               reason=f"not a dict: {type(predicate).__name__}")
    # Vocabulary normalization happens HERE, at the single dispatch chokepoint,
    # so every caller (selector filter, pre-claim recheck, verify-check-eval)
    # gets it without needing to know it exists. Non-mutating — the stored
    # record is never rewritten ().
    predicate = normalize_check(predicate)
    ptype = predicate.get("type", "")
    handler = PREDICATE_TYPES.get(ptype)
    if handler is None:
        return _open_at_limit(predicate, _unevaluable(ptype or "missing", predicate.get("id"),
                                                      reason="unknown predicate type"))
    # After normalization, so an aliased command type is covered too.
    if not command_cache and ptype == "command_succeeds":
        handler = functools.partial(handler, read_cache=False)
    try:
        result = handler(predicate)
    except Exception as e:
        result = _unevaluable(ptype, predicate.get("id"),
                               reason=f"evaluator error: {type(e).__name__}: {e}")
    return result if result.passed else _open_at_limit(predicate, result)


#: What a goal reads while it can still complete.
_OPEN_GOAL_STATUSES = ("pending", "in-progress", "blocked")


def _open_at_limit(predicate: dict, failed: PredicateResult) -> PredicateResult:
    """A stored wait whose time limit has passed passes, and says that its event was NOT seen ().

    Without this a wait on an event that never comes hides its goal for good, and a check that can
    never be evaluated does the same. A wait on an event is stamped `net_at` when it is stored or filed
    (gates/net_backoff.py). It is honoured here, so everything that asks "may this goal be offered?"
    (the selector, the claim gate) gets one answer. What asks "has the event happened?" (the defer
    sweep, the writer, a not-due release, unseen_events) evaluates net_backoff.event_only(wait).
    A wait on another goal holds past its limit while that goal is open: what keeps it is looked for there.
    It opens when that goal ended without completing, was parked, completed before the cutoff, or cannot
    be read: nobody is known to work towards that completion then.
    A completion check never passes by waiting: no writer gives it the key, and the daemon takes the
    key off a check in a `verification` it is asked to store (limit_new_waits)."""
    limit = _net_backoff.parse_ts(predicate.get(_net_backoff.NET_AT))
    if limit is None or datetime.now() < limit:
        return failed
    if failed.type == _net_backoff.GOAL_WAIT \
            and (failed.observed_value or {}).get("status") in _OPEN_GOAL_STATUSES:
        return failed
    return PredicateResult(
        passed=True, type=failed.type, predicate_id=failed.predicate_id,
        observed_value={"event_seen": False, "net_at": predicate[_net_backoff.NET_AT],
                        "event_check": failed.observed_value},
        reason=f"TIME LIMIT {predicate[_net_backoff.NET_AT]} reached, the event was NOT seen: {failed.reason}")


def unseen_events(goal: dict, *, budget_seconds: float = 60) -> List[str]:
    """What this goal waited for and nobody has seen happen, one text each, for the agent that claims
    it (g-353-13847).

    A time limit brings a goal back whether or not the event came. So each wait whose limit has passed
    is asked again without it, and only one that still fails is named. The claim waits for this: once
    `budget_seconds` are used up the rest are named unasked. A hold in words is named unless a wait on an
    event was stored with it, in the day before or later: nothing else could have seen what it says."""
    verification = goal.get("verification")
    waits = verification.get("preconditions") if isinstance(verification, dict) else None
    waits = [w for w in waits if isinstance(w, dict) and w.get("type")] if isinstance(waits, list) else []
    unseen, now, began = [], datetime.now(), time.monotonic()
    for w in waits:
        limit = _net_backoff.parse_ts(w.get(_net_backoff.NET_AT))
        if limit is None or limit > now:
            continue
        text = f"{w.get('id') or w['type']}: {w.get('description') or w.get('command') or w['type']}"
        if time.monotonic() - began > budget_seconds:
            unseen.append("(not looked at again) " + text)
        elif not evaluate(_net_backoff.event_only(w), command_cache=False).passed:
            unseen.append(text)
    words = str(goal.get("defer_reason") or "").strip()
    if words.lower().startswith(_net_backoff.WORDS_WAIT_PREFIX):
        written = _net_backoff.parse_ts(goal.get("defer_reason_set_at"))
        since = written - timedelta(days=1) if written else datetime.min
        if not any((_net_backoff.parse_ts(w.get("stored_at")) or datetime.min) >= since for w in waits
                   if _net_backoff.waits_on_event(w)):
            unseen.append(words)
    return unseen


def evaluate_all(predicates: List[dict], *, mode: str = "fail_fast",
                 include_skippable: bool = True,
                 command_cache: bool = True) -> List[PredicateResult]:
    """Evaluate a list of predicates.

    mode='fail_fast' stops at first failure. mode='all' evaluates every one.
    include_skippable=False drops predicates with selector_skip=True before
    evaluating — used by the goal-selector filter to skip expensive checks.
    command_cache=False is passed to evaluate() (see there).
    """
    results: List[PredicateResult] = []
    for p in predicates:
        if not include_skippable and isinstance(p, dict) and p.get("selector_skip"):
            continue
        r = evaluate(p, command_cache=command_cache)
        results.append(r)
        if mode == "fail_fast" and not r.passed:
            break
    return results


# ---------------------------------------------------------------------------
# CLI (debug / SKILL pseudocode helper)
# ---------------------------------------------------------------------------

def _cli_goal(goal_id: str, types_filter: str = "structured") -> int:
    """Evaluate preconditions for a single goal by ID. Prints JSON.

    Lookup order: world live queue, then agent live queue (if bound).
    The archive is intentionally not searched — precondition evaluation
    only makes sense for goals still in play.

    Empty-results contract (g-302-03 — documents the upstream semantics
    that g-302-02's bash-enforced precondition-defer-recheck explicitly
    works around):

        Exit 0 from this CLI means "all evaluated predicates passed
        OR no predicates were evaluated (vacuous truth)". The final
        `return 0 if all(...) else 1` is mathematically correct —
        Python's `all([])` returns True — but semantically ambiguous
        for callers that treat exit 0 as "everything checked out
        and the goal is unblocked".

        Callers that need "at least one predicate evaluated" must
        inspect the JSON `results` array length BEFORE trusting the
        exit code. goal-selector.py demonstrates the correct upstream
        pattern at L981 (`if struct_pcs:` pre-filter), and
        precondition-defer-recheck.py mirrors it (struct_pc_count==0
        → SKIP with reason "no structured preconditions to evaluate
        — defer is free-form, LLM judgment required").

        Phase 0.5b.3 of aspirations-precheck/SKILL.md previously
        relied on this CLI's exit code alone and would false-clear
        free-form defers. g-302-02 replaced that loop with the
        in-process bash-enforced sweep specifically to avoid this
        ambiguity. See `core/scripts/precondition-defer-recheck.py`
        for the canonical pre-filter + evaluate_all + clear pattern.
    """
    import aspirations as asp_mod  # noqa: F401  (read_jsonl / find_goal below)

    # Same observer-independence fix as _goal_queue_paths' own docstring
    # describes (, defect 2): this CLI is what outcome 2 of that goal
    # says to demonstrate the fix WITH, so it must not itself be blind to a
    # goal that lives in another agent's queue or in the archive.
    search_paths = _goal_queue_paths()

    for path in search_paths:
        if not Path(path).exists():
            continue
        items = asp_mod.read_jsonl(path)
        res = asp_mod.find_goal_in_aspirations(items, goal_id)
        if not res:
            continue
        goal = res[2]["goals"][res[1]]
        pcs = goal.get("verification", {}).get("preconditions") or []
        if types_filter == "structured":
            pcs = [p for p in pcs if isinstance(p, dict) and "type" in p]
        # Live, never answered from the command memo: this CLI is the pre-claim
        # re-check (predicate-eval.sh --goal), which exists to catch a gate that
        # flipped AFTER selection, so a selection-time verdict cannot answer it.
        # What it measures is still stored (see COMMAND_CACHE_FILE).
        results = [r.to_dict() for r in evaluate_all(pcs, mode="all", command_cache=False)]
        print(json.dumps({"goal_id": goal_id, "results": results}, indent=2, default=str))
        # Vacuous-truth: all([]) == True, so an empty results list returns 0
        # (no structured preconditions to evaluate). Cross-references:
        # goal-selector.py L981 (if struct_pcs: pre-filter) +
        # precondition-defer-recheck.py (empty struct_pcs → SKIP, NOT clear) +
        # aspirations-precheck/SKILL.md Phase 0.5b.3 +  (the bash-
        # enforced sweep that exists specifically to avoid relying on this
        # exit code alone). See _cli_goal docstring for the full contract.
        return 0 if all(r["passed"] for r in results) else 1

    print(json.dumps({"goal_id": goal_id, "error": "not found"}, indent=2))
    return 2


def _cli_predicate(raw_json: str) -> int:
    try:
        p = json.loads(raw_json)
    except json.JSONDecodeError as e:
        print(json.dumps({"error": f"invalid JSON: {e}"}))
        return 2
    result = evaluate(p)
    print(json.dumps(result.to_dict(), indent=2, default=str))
    return 0 if result.passed else 1


def _cli_unseen_events(claim_response: str) -> int:
    """The notice aspirations-claim.sh prints for the goal in this claim response, or nothing ()."""
    try:
        goal = json.JSONDecoder().raw_decode(claim_response)[0]["goal"]
    except (ValueError, KeyError, TypeError):
        return 0  # no goal to speak of: the claim says so itself
    unseen = unseen_events(goal) if isinstance(goal, dict) else []
    if unseen:
        print("[aspirations-claim] NO RECORD THAT THIS HAS HAPPENED (g-353-13847): "
              + str(goal.get("goal_id") or goal.get("id") or "?") + " waited for "
              + " | ".join(" ".join(text.split())[:240] for text in unseen) + ".\n"
              "    Look first, and never work on as if it had happened. If it has not, find who must act: do that "
              "step yourself, name the open goal that does it, or file that goal at this one's priority (below "
              "HIGH it parks). Then wait on that goal "
              "(goal_completed_after or blocked_by), not on words. A new wait on an event takes the place of the "
              "stored ones named here; store one of them again to keep it.")
    return 0


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Evaluate structured preconditions.")
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("--goal", help="Goal ID to evaluate preconditions for")
    grp.add_argument("--predicate", help="One predicate as JSON string")
    grp.add_argument("--unseen-events", action="store_true",
                     help="Read a claim response on stdin; name what its goal waited for and nobody has seen")
    ap.add_argument("--types", default="structured",
                    help="structured | all (default: structured)")
    args = ap.parse_args()

    if args.goal:
        sys.exit(_cli_goal(args.goal, args.types))
    elif args.unseen_events:
        sys.exit(_cli_unseen_events(sys.stdin.read()))
    else:
        sys.exit(_cli_predicate(args.predicate))


if __name__ == "__main__":
    main()
