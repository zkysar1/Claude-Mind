#!/usr/bin/env python3
# domain-leak-exempt: the upstream repo name is a LIVE DEFAULT in this file, not an
# example. `os.environ.get("MIND_UPSTREAM", <upstream>)` and the sibling-clone
# fallback `project_root.parent / <upstream>` ARE the resolution chain
# pull-promotion.md specifies, and the docstring + operator-facing error string that
# name the same path must stay byte-consistent with them — a diagnostic that names a
# placeholder instead of the path actually resolved is worse than the leak. Literal
# path operand: the functional case domain-free-examples.md § Marker Restriction
# reserves the marker for.
#
# SCOPE CAVEAT (g-115-10050 — 116 marked files, the marker is an over-used route):
# this marker suppresses EVERY blocklist term in this file, not just the upstream id.
# Keep unrelated domain content out of this file; it would now pass the gate silently.
# (g-373-123)
"""Framework-pull executor: the ADOPTING side of the promotion chain.

Implements `core/config/conventions/pull-promotion.md` (C1-C7 + addenda a-d)
end to end:

    fetch-tags -> tag-compare -> quiesce -> preflight -> decision-registry gate
    -> import-closure -> seed-delta -> copy -> verify -> adopt   (or rollback)

Staging->downstream is a PULL: the adopting Mind decides *when*, inside its own
idle window, and no upstream actor touches its disk. This script is that Mind's
executor.

DESIGN: every decision is a PURE function over already-fetched data, so the
gate logic is testable without a live remote. The I/O layer (git, preflight,
suite) is a thin shell around them.

REUSE, NEVER FORK (the goal's explicit mandate + the convention's
existing-machinery inventory): the drift verdict comes from
`promotion-preflight.py` and the evidence ledger from
`promotion-plan-triage.sh`. This script contains NO second reconciler -- it
consumes their output and adds only the pull-side sequencing the push side
has no reason to own.

Exit codes:
  0  OK        -- plan produced, or adoption completed and verified
  2  BLOCKED   -- an unresolved gate (drift with unregistered files, KERNEL
                  escalation, dirty/incoming intersection, a copied file that
                  would fail at import, auth failure).
                  The Mind keeps running its installed tag, which is a
                  correct and safe state (C6 fail-closed).
  3  ROLLED_BACK -- adoption ran, verify went red, rollback executed
  1  ERROR     -- bad invocation / unreadable inputs
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runtime_bash import BASH  # noqa: E402  (guard-580: never bare "bash")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_BLOCKED = 2
EXIT_ROLLED_BACK = 3

# Registry classes (pull-promotion.md addendum a). KERNEL is down-only
# (guard-097/guard-098) and NEVER auto-resolves.
CLASS_KEEP_PROD_AHEAD = "keep-prod-ahead"
CLASS_BACK_PORT_FILED = "back-port-filed"
CLASS_KERNEL_ESCALATE = "KERNEL-escalate"
HONORED_CLASSES = frozenset({CLASS_KEEP_PROD_AHEAD, CLASS_BACK_PORT_FILED})

# Preflight JSON buckets that represent target-ahead-or-orphan drift, i.e. the
# files a blind copy would clobber or delete. Sourced from
# promotion-preflight.py's own emit block; source_ahead_* is deliberately NOT
# here (the source leading is the normal reason to pull).
BLOCKING_BUCKETS = (
    "orphan_risk_core", "orphan_risk_skills",
    "target_ahead_core", "target_ahead_skills",
    "ambiguous_core", "ambiguous_skills",
    # g-115-10758: source-ahead files still carrying target-only lines (a dict,
    # keyed by path). Absent here, they drifted the preflight yet never needed
    # a registered decision, so an adopt overwrote them silently.
    "line_level_prod_ahead",
)

SEED_FILE = "core/config/world-aspirations-initial.jsonl"

# Daemon-read surface OUTSIDE mind-api-code-changed.sh's predicate. The
# predicate is keyed on daemon CODE (mind_api/src, core/scripts/_*.py, seven
# named modules) and core/config is measurably absent from it (0 hits) while
# the daemon reads core/config at runtime -- pull-promotion.md addendum d.
DAEMON_CONFIG_SURFACE = "core/config/"


# ---------------------------------------------------------------- pure logic

_SEMVER_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def semver_key(tag: str):
    """Sort key for a vMAJOR.MINOR.PATCH tag, or None if not that shape.

    NEVER sort tags lexically: pull-promotion.md records that `git tag --list`
    sorts lexically, so v2.9.4 tails ABOVE v2.12.3 and a lexical `tail -1`
    silently picks an older release as "newest".
    """
    m = _SEMVER_RE.match((tag or "").strip())
    if not m:
        return None
    return tuple(int(g) for g in m.groups())


def newest_tag(tags):
    """Newest vX.Y.Z tag by SEMVER order. Non-semver tags are ignored."""
    keyed = [(semver_key(t), t) for t in (tags or [])]
    keyed = [(k, t) for k, t in keyed if k is not None]
    if not keyed:
        return None
    return max(keyed)[1]


def tag_status(installed: str | None, newest: str | None) -> str:
    """'no-source' | 'unknown-installed' | 'current' | 'newer-available' | 'ahead'."""
    if not newest:
        return "no-source"
    ki, kn = semver_key(installed or ""), semver_key(newest)
    if ki is None:
        return "unknown-installed"
    if ki == kn:
        return "current"
    return "newer-available" if ki < kn else "ahead"


def parse_installed_release(text: str) -> dict:
    """Parse world/installed-release.yaml. Missing/blank -> {} (never raise).

    A first-ever pull legitimately has no such file; treating that as an error
    would make the executor unusable on exactly the Mind that most needs it.
    """
    if not text or not text.strip():
        return {}
    try:
        import yaml
        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def render_installed_release(d: dict) -> str:
    import yaml
    return yaml.safe_dump(d, sort_keys=False, default_flow_style=False)


def parse_decisions(text: str) -> list:
    """Parse world/promotion-decisions.yaml -> list of decision rows.

    Unparseable or absent -> [] (an EMPTY registry, which is the fail-CLOSED
    direction: with no honored rows every flagged file is unregistered and the
    pull stops).
    """
    if not text or not text.strip():
        return []
    try:
        import yaml
        data = yaml.safe_load(text)
    except Exception:
        return []
    if isinstance(data, dict):
        rows = data.get("decisions") or []
    elif isinstance(data, list):
        rows = data
    else:
        rows = []
    return [r for r in rows if isinstance(r, dict) and r.get("path")]


def collect_flagged(preflight: dict) -> list:
    """Every distinct path the preflight flagged as target-ahead/orphan/ambiguous."""
    out = []
    for bucket in BLOCKING_BUCKETS:
        for p in (preflight.get(bucket) or []):
            if p not in out:
                out.append(p)
    return sorted(out)


def gate_drift(preflight: dict, decisions: list) -> dict:
    """THE gate. Decide whether a drifted preflight may proceed.

    Rules, in precedence order (pull-promotion.md addendum a):
      1. Any KERNEL-escalate row matching a flagged path STOPS the adoption and
         goes to a human -- never resolved by the executor, regardless of what
         else is registered. KERNEL is down-only (guard-097/guard-098).
      2. The preflight's OWN kernel_up_conflict bucket stops it too, even with
         no registry row: a prod leading on KERNEL is an anomaly.
      3. A flagged path with an honored row (keep-prod-ahead / back-port-filed)
         is satisfied. keep-prod-ahead paths are re-grafted on EVERY pull.
      4. Any remaining flagged path is UNREGISTERED -> STOP.
    """
    flagged = collect_flagged(preflight)
    by_path = {}
    for row in decisions:
        by_path.setdefault(str(row.get("path")), row)

    kernel_escalate, grafts, back_ported, unregistered = [], [], [], []
    for p in flagged:
        row = by_path.get(p)
        cls = (row or {}).get("class")
        if cls == CLASS_KERNEL_ESCALATE:
            kernel_escalate.append(p)
        elif cls == CLASS_KEEP_PROD_AHEAD:
            grafts.append(p)
        elif cls == CLASS_BACK_PORT_FILED:
            back_ported.append(p)
        else:
            unregistered.append(p)

    # Rule 2: preflight-detected KERNEL conflicts escalate even unregistered.
    for p in (preflight.get("kernel_up_conflict") or []):
        if p not in kernel_escalate:
            kernel_escalate.append(p)
        if p in unregistered:
            unregistered.remove(p)
        if p in grafts:
            grafts.remove(p)
        if p in back_ported:
            back_ported.remove(p)

    blockers = []
    if kernel_escalate:
        blockers.append("kernel-escalate")
    if unregistered:
        blockers.append("unregistered-drift")

    return {
        "flagged": flagged,
        "kernel_escalate": sorted(kernel_escalate),
        "grafts": sorted(grafts),
        "back_ported": sorted(back_ported),
        "unregistered": sorted(unregistered),
        "blockers": blockers,
        "proceed": not blockers,
    }


def disjoint(dirty, incoming) -> list:
    """C5 half 2: intersection of locally-dirty and incoming-change sets.

    Non-empty ⇒ do not adopt. This check protected 14 dirty files in the
    2026-08-11 run.
    """
    return sorted(set(dirty or []) & set(incoming or []))


def needs_daemon_recycle(changed_paths) -> bool:
    """Addendum d: restart when the adopted range touches core/config/**.

    post-merge already recycles for daemon CODE; core/config is read at runtime
    but is absent from mind-api-code-changed.sh's predicate, so nothing fires.
    """
    return any(str(p).startswith(DAEMON_CONFIG_SURFACE) for p in (changed_paths or []))


def seed_delta(old_text: str, new_text: str) -> list:
    """Addendum b: seed records present in NEW and absent from OLD.

    World seeds fire only at INIT, so a new seed record shipped in a release
    never reaches an already-initialised Mind. Compared by record `id` when
    present, else by the raw line, because a reformatted-but-identical record
    is not new work.
    """
    def index(text):
        out = {}
        for line in (text or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                key = rec.get("id") or line
            except Exception:
                rec, key = {"_raw": line}, line
            out[key] = rec
        return out

    old, new = index(old_text), index(new_text)
    return [new[k] for k in new if k not in old]


# ------------------------------------------------------------------ io layer

def git(repo, *args, timeout=180):
    """Run git in `repo`. Returns (rc, stdout, stderr). Never raises."""
    try:
        p = subprocess.run(["git", "-C", str(repo), *args],
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except Exception as exc:  # pragma: no cover - environment failure
        return 127, "", str(exc)


def fetch_tags(repo, *remote):
    """rb-4716: NEVER conclude staleness from an unfetched repo. Fetch FIRST."""
    return git(repo, "fetch", "--tags", "--quiet", *remote, timeout=300)


def list_tags(repo) -> list:
    rc, out, _ = git(repo, "tag", "--list", "v*", "--sort=v:refname")
    return out.splitlines() if rc == 0 else []


def dirty_files(repo) -> list:
    """Locally-modified AND untracked files, one path per FILE.

    `--untracked-files=all` is load-bearing, not tidiness: plain
    `git status --porcelain` COLLAPSES an untracked directory to a single
    `?? core/` row, so a file inside a newly-created directory never appears
    as its own path. The C5 disjointness check intersects this set against the
    incoming file list, so the collapsed form silently reports "no clash" for
    exactly the files it exists to protect. Caught by
    test_build_plan_blocks_on_dirty_incoming_intersection.
    """
    rc, out, _ = git(repo, "status", "--porcelain", "--untracked-files=all")
    if rc != 0:
        return []
    files = []
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            files.append(parts[1].strip())
    return files


def range_files(repo, a: str, b: str) -> list:
    rc, out, _ = git(repo, "diff", "--name-only", f"{a}..{b}")
    return out.splitlines() if rc == 0 else []


_VERSION_RE = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']""", re.M)


def tree_version(repo, ref: str = "HEAD") -> str | None:
    """The release a commit's files say they are ("v2.12.150"), or None.

    A release's tag is "v" + the version its files carry, so this names what a
    checkout HOLDS. The record (world/installed-release.yaml) and `git describe`
    name what was once merged, and go on naming it after a step back.
    """
    m = _VERSION_RE.search(show_file(repo, ref, "mind_api/src/__init__.py"))
    return "v" + m.group(1) if m else None


def files_as_in(repo, paths, source, ref: str) -> set:
    """Those of `paths` that the working tree of `repo` holds exactly as `source` has them at `ref`
    (a path that neither has counts)."""
    rc, out, _ = git(source, "ls-tree", "-r", ref)
    if rc != 0:
        return set()
    there = {rel: meta.split()[2] for meta, rel in (line.split("\t", 1) for line in out.splitlines())}
    present = [p for p in paths if (Path(repo) / p).is_file()]
    r = subprocess.run(["git", "-C", str(repo), "hash-object", "--stdin-paths"], capture_output=True, text=True,
                       encoding="utf-8", input="".join(f"{p}\n" for p in present), timeout=300)
    here = dict(zip(present, r.stdout.split())) if r.returncode == 0 else {}
    return {p for p in paths if (p in here or p not in present) and here.get(p) == there.get(p)}


def tag_sha(repo, tag: str) -> str | None:
    rc, out, _ = git(repo, "rev-list", "-n", "1", tag)
    return out.strip() if rc == 0 and out.strip() else None


def show_file(repo, ref: str, path: str) -> str:
    rc, out, _ = git(repo, "show", f"{ref}:{path}")
    return out if rc == 0 else ""


def run_preflight(source, target, script_dir: Path, kept=()):
    """Scoped CALL to the shared drift gate. Returns (rc, parsed_json_or_None).

    The import-closure check rides every call (g-393-20). `kept` names the paths the
    adopt re-grafts, which the check reads at the target's version."""
    cmd = [sys.executable, str(script_dir / "promotion-preflight.py"),
           "--source", str(source), "--target", str(target), "--json", "--import-closure"]
    for rel in kept:
        cmd += ["--kept", rel]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except Exception as exc:  # pragma: no cover
        return 1, {"error": str(exc)}
    try:
        return p.returncode, json.loads(p.stdout)
    except Exception:
        return p.returncode, None


def suite_env() -> dict:
    """The environment every C4 pytest process runs under.

    The executor's own, with the backend pinned to local (guard-955) and output
    unbuffered. run_suite() hands it to the runner, which copies it for its
    chunks, and the solo re-run of a new red (run_solo_file) takes the SAME dict,
    so "with the leg's env" holds by construction and not by two literals that
    must be kept in step (guard-2920: a solo run whose env differs from the
    suite's measures something else and reads as a pass).
    """
    return dict(os.environ, STORAGE_BACKEND="local", PYTHONUNBUFFERED="1")


def run_suite(project_root: Path, log_path: Path):
    """C4 verify. STORAGE_BACKEND=local is MANDATORY on an own-cloud box
    (guard-955): a tmp-world write otherwise collides on the PRODUCTION S3 key.
    """
    env = suite_env()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8", errors="replace") as fh:
        try:
            # cwd is EXPLICIT, not inherited. The runner resolves its own
            # SCRIPT_DIR from $0, but pytest's rootdir/conftest discovery and
            # every relative path inside the suite resolve against the PROCESS
            # cwd -- so an inherited cwd would run the worktree's scripts
            # against the live tree's files, which is precisely the split this
            # C4 change exists to remove.
            p = subprocess.run([BASH, (project_root / "core/scripts/run-full-suite.sh").as_posix()],
                               cwd=str(project_root),
                               stdout=fh, stderr=subprocess.STDOUT, env=env, timeout=14400)
            rc = p.returncode
        except Exception as exc:  # pragma: no cover
            fh.write(f"\nrunner failed: {exc}\n")
            rc = 1
    text = log_path.read_text(encoding="utf-8", errors="replace")
    verdict = None
    for line in text.splitlines():
        if line.startswith("VERDICT:"):
            verdict = line.strip()
    return rc, verdict, text


# The halves run-full-suite.sh gates its own exit code on, in the order it
# tests them (run-full-suite.sh:461-465). "domain" is the deployment-owned
# half; every other half is framework-owned. SSOT for the split is that exit
# block -- read it before editing this tuple.
FRAMEWORK_HALVES = ("invisible", "deferred")
DEPLOYMENT_HALVES = ("domain",)


def suite_is_green(rc: int, verdict: str | None, halves=None) -> bool:
    """Read the VERDICT line first, never the totals.

    A missing verdict is NOT green: run-full-suite reports what it RAN, and an
    absent verdict means the chunked half never reached its conclusion
    (guard-1760). INVALID means the numbers mean nothing.

    `halves` is the parsed halves.jsonl record (see read_halves). When it is
    supplied, a red DOMAIN half no longer blocks the adoption -- it is reported
    separately instead. Measured justification, and why this is scoped rather
    than relaxed: core/config/conventions/pull-promotion.md, "The domain half
    does not gate adoption".

    FAIL-SAFE DIRECTION (g-360-19): with `halves` absent or unreadable this is
    byte-for-byte the old strict predicate (rc == 0). Missing evidence NEVER
    turns a red run green -- the loosening requires positive proof of WHICH
    half was red.
    """
    if verdict is None:
        return False
    if "CLEAN" not in verdict:
        return False
    if rc == 0:
        return True
    if not halves:
        return False
    # rc != 0 and the chunked half said CLEAN, so the red is in one of the
    # non-chunked halves. Green only if EVERY framework-owned half is clean and
    # at least one deployment-owned half actually accounts for the red -- an
    # unexplained rc stays red.
    by_half = {h.get("half"): h for h in halves if isinstance(h, dict)}
    for name in FRAMEWORK_HALVES:
        row = by_half.get(name)
        if row is not None and row.get("rc") not in (0, None):
            return False
    return any((by_half.get(n) or {}).get("rc") not in (0, None)
               for n in DEPLOYMENT_HALVES)


def suite_out_dir(project_root: Path):
    """Resolve the runner's log dir the SAME way run-full-suite.sh does.

    One call to the runner's own --print-out-dir, never a re-derivation of its
    default (guard-2676: the layout is the runner's to own, not ours).
    """
    try:
        p = subprocess.run(
            [sys.executable, (project_root / "core/scripts/run-full-suite.py").as_posix(),
             "--print-out-dir"],
            cwd=str(project_root), capture_output=True, text=True, timeout=120)
    except Exception:
        return None
    out = (p.stdout or "").strip()
    return Path(out) if p.returncode == 0 and out else None


def read_halves(out_dir):
    """Parse <out_dir>/halves.jsonl -> list of dicts. [] when unreadable.

    Returning [] rather than raising is deliberate: an absent record must land
    on suite_is_green's strict branch (see its FAIL-SAFE note), never abort C4.
    """
    if not out_dir:
        return []
    f = Path(out_dir) / "halves.jsonl"
    rows = []
    try:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        return []
    return rows


# ----------------------------------------- C4 baseline differential (opt-in)
#
# Strict C4 asks "is the suite green?". A deployment whose own suite is red
# BEFORE the adoption, for reasons it owns, can never answer yes, so every
# adoption rolls back. --c4-baseline asks the question C4 exists for instead --
# "did THIS adoption add a red?" -- by running the same suite on the pre-adopt
# commit, on the same box, and comparing failing node ids. Strict stays the
# default. Normative text: pull-promotion.md, "C4 baseline differential";
# measurement and reasoning: core/config/rationale/c4-baseline-differential.md.

_RED_LINE = re.compile(r"^(?:FAILED|ERROR) (\S.*?)(?: - .*)?$")
_NODE_ID = re.compile(r"^[\w./\\-]+\.py(?:::|$)")


def failing_node_ids(text: str) -> set:
    """Full pytest node ids named by FAILED/ERROR short-summary lines.

    FULL ids, [param] included: run-full-suite.py's own failing_tests() drops
    the class and the parametrize id so a person can cite the function, and a
    differential built on that would let a NEW failing parameter of an
    already-red test hide behind it. A line counts only when its id STARTS with
    a .py path (then "::" or the end), so a free-text ERROR line from the runner
    cannot enter the set. An id is cut at the first " - ", as the runner's own
    parser does; a [param] containing " - " is cut the same way in both runs.
    """
    out = set()
    for line in (text or "").splitlines():
        m = _RED_LINE.match(line.rstrip())
        if m and _NODE_ID.match(m.group(1)):
            out.add(m.group(1).strip())
    return out


def failing_node_ids_from_dir(out_dir) -> set:
    """Union of failing_node_ids over <out_dir>/chunk-*.log.

    The chunk logs, NOT the runner's stdout: on a GENUINE verdict the runner
    prints failing FILES with counts and never the node ids, so a parse of the
    captured stdout finds nothing and would read as "no reds". The runner
    rotates the previous run's chunk logs aside before it starts and this glob
    is not recursive, so one run's ids cannot leak into the next run's set.
    Absent or unreadable -> the empty set, which verify_with_baseline treats as
    unprovable, never as clean.
    """
    ids = set()
    if not out_dir:
        return ids
    try:
        for f in sorted(Path(out_dir).glob("chunk-*.log")):
            ids |= failing_node_ids(f.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return set()
    return ids


_INVISIBLE_FAIL_LINE = re.compile(r"^FAIL\(rc=-?\d+\) (\S+)(?: \(shell\))?\s*$")


def failing_invisible_files(text: str) -> set:
    """File names the invisible half reported FAIL, read from the run's stdout.

    halves.jsonl keeps the half's rc and ONE summary line, and run-full-suite.sh
    deletes the half's own log right after recording it, so the names exist in
    exactly one place: the runner's stdout, which run_suite() already captures
    for both the adopt-commit run and the baseline run. The runner prints one
    `FAIL(rc=N) <file>` line per red file (`<file> (shell)` for the shell half).
    Anchored at the line start, so a failing test's OWN output -- the runner
    indents the last eight lines of it under `    | ` -- cannot enter the set.
    """
    out = set()
    for line in (text or "").splitlines():
        m = _INVISIBLE_FAIL_LINE.match(line)
        if m:
            out.add(m.group(1))
    return out


def _half_red(halves, name) -> bool:
    """True when halves.jsonl has a row for `name` and its rc is nonzero."""
    row = {h.get("half"): h for h in halves or [] if isinstance(h, dict)}.get(name)
    return row is not None and row.get("rc") not in (0, None)


def _verdict_trustworthy(verdict) -> bool:
    """The run concluded and its numbers mean something: CLEAN or GENUINE.

    INVALID (contended, tree-moved, hung, could not spawn) and a missing
    verdict mean the failing set is not evidence about the tree (guard-1760).
    """
    return bool(verdict) and "INVALID" not in verdict \
        and ("CLEAN" in verdict or "GENUINE" in verdict)


# --------------------------------------------------- C4 in a pinned worktree

# The gitignored runtime state a `git worktree add --detach` checkout does NOT
# inherit. Each row is (source-relative-path, destination-relative-path, mode).
# A missing source is SKIPPED, never fatal: not every deployment has every file.
#
# guard-5253 states the generalization this table serves and warns against
# memorizing it: ask what NON-GIT state the run reads, because the list grows
# with the daemon surface. Each entry below cost a voided ~40-minute run:
#   local-paths.conf  absent -> WORLD_DIR/META_DIR resolve EMPTY, 0 passed /
#                     106 errors, an INVALID run that reads as catastrophic
#   .env.local        absent -> the invisible + domain halves fail with
#                     "ERROR: .env.local not found", and --triage cannot see it
#                     because --triage reads the CHUNK logs only (guard-5702)
#   daemon.port       absent -> "daemon not reachable"; and a COPY goes STALE
#                     when the daemon recycles mid-run, which a `test -f` check
#                     cannot detect -- hence symlink (guard-5702 action_hint)
#   .mind-data        absent -> on a .mind-data deployment _paths._resolve_tier
#                     skips tiers 2-3 (both gated on the dir existing) and, with
#                     no local-paths.conf, returns None
WORKTREE_RUNTIME_STATE = (
    (".env.local", ".env.local", "copy"),
    ("mind_api/state/daemon.port", "mind_api/state/daemon.port", "symlink"),
    (".mind-data", ".mind-data", "symlink"),
)

# Agent-scoped members of the same table, appended once the agent is known.
# COPY, never symlink, and the reason is the exact inverse of daemon.port's:
# there staleness is the hazard and mutation is impossible, so a symlink wins;
# here the file is rewritten continuously by the live loop AND a test may write
# to it, so a symlink would let a scratch suite mutate the agent-wide working
# memory. An isolated snapshot is both sufficient and safe.
#   local-paths.conf   absent -> WORLD_DIR/META_DIR resolve EMPTY
#   the working-memory snapshot absent -> measured 2026-09-04 (alpha, cc-13):
#     test-wm-prune-cadence-protection.sh dies `cp: cannot stat
#     .../session/working-memory.yaml: No such file or directory`, rc=1, in a
#     worktree at BOTH the change under test AND its parent commit. A red that
#     reads as a regression and is pure environment.
AGENT_RUNTIME_STATE = (
    ("agents/{agent}/local-paths.conf", "copy"),
    ("agents/{agent}/session/working-memory.yaml", "copy"),
)


def bridge_runtime_state(project_root: Path, wt: Path, agent: str | None) -> list:
    """Populate a detached worktree with the gitignored state the suite reads.

    Returns one row per item: {"item", "mode", "ok", "detail"}. Never raises --
    a bridge failure must surface in the adopt report's verify step, not as a
    traceback that skips the worktree teardown. Without the symlink privilege
    (Windows, no Developer Mode) both symlink rows read ok False and the run goes
    on without them. A directory junction is not the way round that: `git worktree
    remove` deletes what a junction points at (measured, g-115-14313).
    """
    import shutil as _sh
    items = list(WORKTREE_RUNTIME_STATE)
    if agent:
        for i, (tmpl, mode) in enumerate(AGENT_RUNTIME_STATE):
            rel = tmpl.format(agent=agent)
            items.insert(i, (rel, rel, mode))
    rows = []
    for src_rel, dst_rel, mode in items:
        src, dst = project_root / src_rel, wt / dst_rel
        row = {"item": src_rel, "mode": mode, "ok": False, "detail": ""}
        try:
            if not src.exists():
                row.update(ok=True, detail="absent at source; skipped")
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() or dst.is_symlink():
                    row["detail"] = "replaced existing"
                    if dst.is_dir() and not dst.is_symlink():
                        _sh.rmtree(dst, ignore_errors=True)
                    else:
                        dst.unlink()
                if mode == "symlink":
                    dst.symlink_to(src, target_is_directory=src.is_dir())
                else:
                    # copy2 carries the mode across, which matters for
                    # .env.local (0600 secrets) -- the worktree lives under a
                    # world-readable /tmp parent.
                    _sh.copy2(src, dst)
                row["ok"] = True
        except OSError as exc:
            row["detail"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)
    return rows


# ------------------------------------------------ the daemon, around the verify
#
# run-full-suite.py REFUSES a run from a linked worktree while a daemon is
# listening for the main checkout (rc 3; guard-5866, guard-6394), and the pinned
# verify below is always a linked worktree. Every deployment has a live daemon,
# so the first real --adopt on one (g-358-237) hit that refusal and rolled back.
# The executor makes the refusal's PRECONDITION true -- no live daemon -- and
# leaves the refusal itself in place as the independent check. It does not
# forward --override-worktree-daemon: that overrides the safety gate on every
# adoption (guard-4817: a gate that refuses correctly and is overridden every
# time reads as noise to the telemetry that decides retirement) and runs the
# configuration guard-6394 measured as worse than the contention it avoids.

def daemon_listening_port(project_root: Path):
    """The port a daemon is ACTUALLY listening on for project_root, else None.

    Connecting is the signal, not the port file: a stale file outlives its
    daemon. This is the question run-full-suite.py's _live_daemon_port asks the
    same way (its refusal is what this module has to get past), and a test pins
    the two probes to each other so they cannot drift.
    """
    try:
        port = int((Path(project_root) / "mind_api" / "state" / "daemon.port")
                   .read_text(encoding="utf-8").strip())
    except Exception:
        return None
    if not 0 < port < 65536:
        return None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return port
    except Exception:
        return None


def _default_daemon_stop(project_root: Path) -> bool:
    """Stop the daemon with the runtime helper's own primitive, rt_daemon_kill.

    SIGTERM, a bounded health-probe wait, then a kill by the KNOWN pids in
    daemon.pid / daemon.parent.pid (the Windows tree-kill lives there). Sourced
    from the target's own _runtime.sh, never re-implemented here. The runtime
    dir is the helper's to resolve: RT_DIR if exported, else mind_api/state.
    """
    try:
        p = subprocess.run(
            [BASH, "-c", 'source "$1" && rt_daemon_kill', "stop-daemon",
             (Path(project_root) / "core/scripts/_runtime.sh").as_posix()],
            cwd=str(project_root), capture_output=True, text=True, timeout=120)
        return p.returncode == 0
    except Exception:  # pragma: no cover
        return False


def quiesce_daemon(project_root: Path, stopper=None, prober=None,
                   wait_s: float = 30.0, sleeper=time.sleep, clock=time.monotonic) -> dict:
    """Bring the main checkout's daemon down, and say whether it is.

    Returns {was_up, port, stopped, quiesced[, detail]}. A box with no daemon is
    already quiesced and nothing is stopped. When the daemon is up it is stopped
    ONCE and then watched, with the same connect probe the runner uses, until it
    stops answering or `wait_s` passes -- a kill loop would race the daemon's own
    shutdown. `quiesced` False means it is still listening: the caller must not
    launch the suite, which the runner would refuse anyway.

    "Keeps it down" is best-effort and the record says so: another live session's
    wrapper can respawn the daemon (rt_ensure_running), and nothing here can stop
    that without disabling the box's auto-spawn for everyone.
    """
    stopper = stopper or _default_daemon_stop
    prober = prober or daemon_listening_port
    port = prober(project_root)
    rec = {"was_up": port is not None, "port": port, "stopped": False, "quiesced": True}
    if port is None:
        return rec
    stopper(project_root)
    deadline = clock() + wait_s
    while prober(project_root) is not None:
        if clock() >= deadline:
            rec["quiesced"] = False
            rec["detail"] = (f"a daemon is still listening on port {port} "
                             f"{wait_s:.0f}s after the stop")
            return rec
        sleeper(0.5)
    rec["stopped"] = True
    return rec


# What a leg's tests RAN under. quiesce_daemon's record also carries was_up,
# stopped and port, which say what the quiesce DID to the box before the run and
# are not comparable between legs: on a box where nothing respawns the daemon, the
# adopt-commit run finds it up and stops it (was_up true) while the baseline run
# finds it already down (was_up false), and both legs then ran with no daemon.
# Keying the comparison on was_up would call the quietest box INVALID every time.
DAEMON_RUN_STATE = ("quiesced", "listening_after_run")
_DAEMON_FLAGS = ("was_up", "stopped", "quiesced", "listening_after_run")


def daemon_state_gap(adopt_rec, base_rec):
    """None when the two legs ran under the same daemon state, else the sentence
    that names BOTH states (g-374-666 scope b).

    Only keys present in BOTH records are compared, so a record that does not
    report one (an older verifier) cannot manufacture a difference: this check
    can only make the verdict stricter, never looser.

    THE LIMIT, stated where it can be read: the flags are sampled around each leg
    (quiesce before, one connect probe after the runner returns), so a daemon that
    came and went DURING a run is invisible here, and two legs whose flags match
    can still have differed in what the tests reached. The downstream operator's
    measurement of the refused v2.12.99 adopt was exactly that case (every flag
    equal in both legs, pull-promotion.md "Solo re-run of the new reds"), which is
    why the solo re-run below, and not this check, is the remedy for it.
    """
    if not isinstance(adopt_rec, dict) or not isinstance(base_rec, dict):
        return None
    differ = [k for k in DAEMON_RUN_STATE
              if k in adopt_rec and k in base_rec and adopt_rec[k] != base_rec[k]]
    if not differ:
        return None

    def fmt(rec):
        return ", ".join(f"{k}={rec[k]}" for k in _DAEMON_FLAGS if k in rec)

    return (f"the two runs did not see the same daemon state ({', '.join(differ)} "
            f"differ), so their failing sets are not comparable and no comparison "
            f"was made -- adopt-commit run: {fmt(adopt_rec)}; pre-adopt baseline "
            f"run: {fmt(base_rec)}")


def verify_in_worktree(project_root: Path, sha: str, log_path: Path,
                       agent: str | None = None, runner=None, bridger=None,
                       collect_failures: bool = False, quiescer=None):
    """C4 verify, pinned at `sha` in a detached worktree off project_root.

    WHY THE LIVE TREE CANNOT BE THE VERIFY TREE: run-full-suite's tree-moved
    detection outranks every other verdict, and HEAD moves under a ~40-minute
    C4 for reasons that have nothing to do with the adoption -- the adopting
    Mind's OWN iteration-push merge is enough. Measured 2026-09-02 on zc-03
    (g-360-19): adopt commit 22:14Z, the loop's merge landed on top by 22:16Z
    while chunk
    00 was still running; the verdict was going to come back tree-moved and
    rollback() -- a `git reset --hard <pre_sha>` -- would have fired, taking
    every uncommitted store write the loop had made during the run with it
    (guard-5846). Pinning the tree makes the verdict a property of the adopted
    commit instead of a race against the loop.

    Returns (rc, verdict, meta). rc is None when the worktree could not be
    created, which suite_is_green reads as not-green via the INVALID verdict.
    The teardown is in a `finally`, per guard-5842: a leftover worktree is not
    inert -- it is a live source of reds elsewhere in the suite.

    With collect_failures=True, meta["failed"] is the sorted list of FAILED and
    ERROR node ids read from the runner's chunk logs (the stdout log does not
    carry them; see failing_node_ids_from_dir) and meta["failed_files"] the
    invisible half's red files, which exist only in the stdout (see
    failing_invisible_files). Off by default: strict C4 never reads either.

    The daemon is quiesced right before the run (see quiesce_daemon); meta["daemon"]
    records what that did and whether a daemon was listening again afterwards.
    """
    import shutil as _sh
    import tempfile as _tf
    runner = runner or run_suite
    bridger = bridger or bridge_runtime_state
    quiescer = quiescer or quiesce_daemon
    meta = {"worktree": None, "sha": sha, "bridge": [], "out_dir": None}

    wt = Path(_tf.mkdtemp(prefix="framework-pull-verify-wt-"))
    rc_a, _, err = git(project_root, "-c", "core.longpaths=true", "worktree", "add",
                       "--detach", str(wt), sha, timeout=600)
    if rc_a != 0:
        _sh.rmtree(wt, ignore_errors=True)
        meta["error"] = f"worktree add rc={rc_a}: {err[:200]}"
        return None, f"VERDICT: INVALID (verify-worktree-unavailable) {meta['error']}", meta
    meta["worktree"] = str(wt)
    try:
        meta["bridge"] = bridger(project_root, wt, agent)
        # After the checkout and the bridge, immediately before the run: the
        # shortest gap in which anything can bring the daemon back. Once per
        # run, so the baseline run gets its own.
        meta["daemon"] = quiescer(project_root)
        if not meta["daemon"].get("quiesced"):
            return None, ("VERDICT: INVALID (daemon-not-quiesced) "
                          + meta["daemon"].get("detail", "")).rstrip(), meta
        # The log lives OUTSIDE the worktree by construction (caller passes a
        # project_root path): a log written INSIDE it makes the teardown below
        # fail "handle still busy" (guard-5842).
        rc, verdict, text = runner(wt, log_path)
        meta["daemon"]["listening_after_run"] = daemon_listening_port(project_root) is not None
        out_dir = suite_out_dir(wt)
        meta["out_dir"] = str(out_dir) if out_dir else None
        meta["halves"] = read_halves(out_dir)
        if collect_failures:
            meta["failed"] = sorted(failing_node_ids_from_dir(out_dir))
            meta["failed_files"] = sorted(failing_invisible_files(text))
        return rc, verdict, meta
    finally:
        git(project_root, "-c", "core.longpaths=true", "worktree", "remove", "--force",
            str(wt), timeout=300)
        _sh.rmtree(wt, ignore_errors=True)


# --------------------------- C4 baseline: the new reds, re-run ALONE (g-374-666)
#
# The differential counts a node id that failed after the adopt and not before as a
# red the adoption added. A chunked 40-minute run makes some of those ids red for
# reasons that are not the release's: a daemon that happened to answer in one leg, a
# neighbouring file's state. A red that also fails when its file runs ALONE on the
# same tree is the code's; one that passes alone is listed as contention and not
# counted (guard-1448). Normative text: pull-promotion.md, "Solo re-run of the new
# reds".
#
# NOT in this mechanism, on purpose: accepting a red that ALSO fails alone, and any
# count-based accept. A pass alone clears that one node id and nothing else.

# The one marker term the leg's runner ALWAYS carries (run-full-suite.py
# marker_terms). Without it a solo run would execute the tests that spawn real
# daemons against mind_api/state, which the pinned worktree symlinks to the LIVE
# checkout's. The runner's other two terms (fleet_layout, frontier_world) are
# decided per box and only ever DESELECT: leaving them off makes the solo select a
# superset, and the accounting in settle_alone (every red must be re-executed alone,
# shown by a PASSED or FAILED line) is what ties the solo to the leg's population.
SOLO_MARKER_EXPR = "not daemon_integration"
SOLO_FILE_TIMEOUT_S = 1800     # run-full-suite.py's own per-file solo bound
SOLO_BUDGET_S = 3600           # every solo run of one adoption together

_GREEN_LINE = re.compile(r"^PASSED (\S.*?)(?: - .*)?$")

# Use-shaped, not word-shaped. Measured 2026-10-14 over core/scripts/tests,
# core/tests/gates and mind_api/tests: 32 of 1761 test files (1.8%) match this, 161
# (9.1%) match the bare words, which would put a tenth of the tree out of reach of
# the remedy on a word like "noise" in a log-filter test.
_RANDOM_USE = re.compile(
    r"\bimport random\b|\bfrom random import\b"
    r"|\brandom\.(?:random|choice|choices|randint|randrange|uniform|shuffle|sample"
    r"|seed|Random|gauss)\b|\bnumpy\.random\b|\bnp\.random\b|\bepsilon\b|\bjitter\b"
    r"|\bexploration_noise\b|\bnoise_scale\b|\bsecrets\.", re.I)


def passed_node_ids(text: str) -> set:
    """Full pytest node ids named by PASSED short-summary lines (the `-rA` form).

    The positive half of a solo reading: a red that passes alone is read from a
    PASSED line naming it, never inferred from the absence of a FAILED one (a run
    that executed nothing has no FAILED line either, guard-2166). Anchored like
    failing_node_ids: an id counts only when it STARTS with a .py path, and it is
    cut at the first " - ", so a [param] is cut the same way in both parsers.
    """
    out = set()
    for line in (text or "").splitlines():
        m = _GREEN_LINE.match(line.rstrip())
        if m and _NODE_ID.match(m.group(1)):
            out.add(m.group(1).strip())
    return out


def randomness_terms(text: str) -> list:
    """The randomness sources a test file's own text names, sorted (guard-3432).

    A pass alone does not bound a stochastic assertion: a test that asserts on a
    margin narrower than the noise spread of the code it exercises passes alone
    most of the time and fails in the suite eventually, and that is the TEST's
    defect, not contention. Whether a spread exceeds a margin cannot be decided
    here, so presence stays counted and is listed as unresolved. This reads the TEST
    FILE only: a randomness source that lives only in the code under test is not
    seen, and such a red is cleared as contention. That limit is the price of a
    check that needs no import graph.
    """
    return sorted({m.group(0).lower() for m in _RANDOM_USE.finditer(text or "")})


def run_solo_file(wt: Path, rel: str, env: dict, timeout: float = SOLO_FILE_TIMEOUT_S):
    """ONE pytest process for ONE test file, inside the pinned worktree (guard-4602).

    Batching files into one process is not a solo re-run: cross-file state inside
    the batch is the contamination the re-run exists to remove. The command is the
    leg's with the file list cut to one: the same interpreter and worktree cwd, the
    same env (suite_env), the one marker term the leg always carried, and `-rA` so
    the summary NAMES every test that passed.

    Returns (row, output). row = {rc, passed, failed, random_terms, error}; `error`
    is set when the run is not a measurement -- pytest did not exit 0 or 1, or it
    accounted for no test (run-full-suite.py _is_measurement: an empty population
    is the UNSAFE reading, never the safe one, guard-2166).
    """
    row = {"rc": None, "passed": [], "failed": [], "random_terms": [], "error": None}
    cmd = [sys.executable, "-u", "-m", "pytest", rel, "-rA", "-m", SOLO_MARKER_EXPR]
    try:
        p = subprocess.run(cmd, cwd=str(wt), env=env, capture_output=True,
                           text=True, errors="replace", timeout=timeout)
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return row, ""
    out = p.stdout or ""
    row["rc"] = p.returncode
    row["passed"] = sorted(passed_node_ids(out))
    row["failed"] = sorted(failing_node_ids(out))
    try:
        row["random_terms"] = randomness_terms(
            (Path(wt) / rel).read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        row["error"] = f"test file unreadable after the run: {exc}"
    if row["error"] is None and (p.returncode not in (0, 1)
                                 or not (row["passed"] or row["failed"])):
        row["error"] = (f"pytest rc={p.returncode} accounted for "
                        f"{len(row['passed']) + len(row['failed'])} test(s) -- "
                        "executed nothing, so this is not a measurement")
    return row, out


def solo_rerun_files(project_root: Path, sha: str, files, log_path: Path, agent=None,
                     verifier=None, bridger=None, quiescer=None, one=None,
                     clock=time.monotonic) -> dict:
    """Re-run each of `files` ALONE in a fresh detached worktree pinned at `sha`, the
    tree the adopt-commit run measured.

    The worktree lifecycle (checkout, runtime-state bridge, daemon quiesce right
    before the runs, teardown in a `finally`) is verify_in_worktree's, reached
    through its `runner` seam rather than copied (guard-2676), so the solo runs start
    from the daemon state a leg starts from. The `halves` and `out_dir` it also reads
    belong to the suite and are ignored here.

    Returns {files: {rel: row}, daemon, markers, error}. `error` is set, and `files`
    is empty, when the worktree could not be made or the daemon would not go down:
    nothing was re-run, which settle_alone reads as "counted".
    """
    verifier = verifier or verify_in_worktree
    one = one or run_solo_file
    rows = {}

    def runner(wt, log):
        env = suite_env()
        deadline = clock() + SOLO_BUDGET_S
        parts = []
        for rel in files:
            if clock() >= deadline:
                rows[rel] = {"rc": None, "passed": [], "failed": [], "random_terms": [],
                             "error": f"the {SOLO_BUDGET_S}s solo budget was spent "
                                      "before this file ran"}
                continue
            row, out = one(wt, rel, env)
            rows[rel] = row
            parts.append(f"===== {rel} (rc={row['rc']})\n{out}")
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        Path(log).write_text("\n".join(parts), encoding="utf-8", errors="replace")
        rc = 1 if any(r.get("error") for r in rows.values()) else 0
        return rc, "VERDICT: SOLO re-runs, one file per process", ""

    extra = {k: v for k, v in (("bridger", bridger), ("quiescer", quiescer))
             if v is not None}
    rc, verdict, meta = verifier(project_root, sha, log_path, agent=agent,
                                 runner=runner, **extra)
    return {"files": rows, "daemon": (meta or {}).get("daemon"),
            "markers": SOLO_MARKER_EXPR, "error": None if rc is not None else verdict}


def settle_alone(new_ids, solo) -> dict:
    """Split the new reds into those that stay COUNTED and those cleared as
    contention, from the solo readings. Pure.

    `solo` is solo_rerun_files' result. A red is cleared ONLY by positive evidence
    that it passed alone: a PASSED line naming it, from a run that was a
    measurement, on a file whose text names no randomness source. Everything else
    stays counted and says why:

      also_red_alone  the node id failed alone too: the code's, so it refuses
      not_rerun       no usable reading of its file (worktree, timeout, budget, rc
                      not 0 or 1, nothing executed)
      unresolved      it passed alone but the reading does not license
                      "contention": the node was not re-executed, so the solo did
                      not measure the population the leg did (guard-2920), or the
                      file names a randomness source (guard-3432)

    A file-level id (a collection ERROR, no "::") is judged on its file: red alone
    when any test in the file failed, cleared when tests ran and every one passed.
    """
    solo = solo or {}
    files = solo.get("files") or {}
    out = {"counted": [], "contention": [], "also_red_alone": [], "not_rerun": [],
           "unresolved": []}
    for nid in new_ids:
        file_level = "::" not in nid
        row = files.get(nid.split("::", 1)[0])
        if row is None or row.get("error"):
            out["not_rerun"].append(
                (nid, (row or {}).get("error") or solo.get("error")
                 or "no solo reading for this file"))
        elif nid in (row.get("failed") or []) or (file_level and row.get("failed")):
            out["also_red_alone"].append(nid)
        elif not (nid in (row.get("passed") or []) or (file_level and row.get("passed"))):
            out["unresolved"].append(
                (nid, "not re-executed alone (skipped, deselected or not collected), "
                      "so the solo did not measure the population the leg did"))
        elif row.get("random_terms"):
            out["unresolved"].append(
                (nid, "the test file names a randomness source ("
                      + ", ".join(row["random_terms"]) + "); a pass alone does not "
                      "bound a stochastic margin"))
        else:
            out["contention"].append(nid)
            continue
        out["counted"].append(nid)
    return out


def verify_with_baseline(project_root: Path, adopt_sha: str, pre_sha: str,
                         log_path: Path, agent: str | None = None, verifier=None,
                         soloer=None):
    """C4 in its opt-in baseline form: green iff the adoption added no red test.

    Strict first. Only when the strict verdict is red does it spend a SECOND
    suite run, on `pre_sha` (this box's tree before the adoption). Green then
    means all of these hold: the adopt-commit run concluded (CLEAN or GENUINE),
    the two runs saw the same daemon state, every node id that failed after the
    adopt and not before passes when its file runs ALONE, and every red file of
    the invisible half also failed on the pre-adopt tree. The deferred half
    names no files, so it is not compared and any red in it is red. Everything
    else is red, with the reason in meta["baseline_refused"] -- including each case
    where the evidence cannot prove "no new reds" (an INVALID run, a GENUINE
    verdict beside an empty failing set, unreadable halves, a red invisible half
    whose files were not read on either run). The cheap refusals run BEFORE the
    second suite run is paid for.

    Two further steps run between the baseline run and the verdict (g-374-666):

    * daemon_state_gap: two legs that differ in the daemon state their tests ran
      under are INVALID, naming both states, and no comparison is made.
    * settle_alone: each new red's FILE is re-run alone, one pytest process per
      file, on a third worktree at `adopt_sha`. A node id that passes alone is
      CONTENTION and is not counted; one that also fails alone, or that the solo
      could not read, or whose pass does not license "contention" (settle_alone
      lists the two exceptions), stays counted. meta["new_reds"] is the list that
      stays counted, meta["contention"] the list cleared. The invisible half is
      not soloed: its files are main()-style and shell, which pytest cannot run.

    `soloer` is injectable like `verifier`; its default is solo_rerun_files.

    Returns (green, verdict, meta): the 3-tuple adopt()'s pinned default verify
    already returns.
    """
    verifier = verifier or verify_in_worktree
    rc, verdict, meta = verifier(project_root, adopt_sha, log_path,
                                 agent=agent, collect_failures=True)
    meta = dict(meta or {})
    post_failed = set(meta.pop("failed", None) or [])
    post_files = set(meta.pop("failed_files", None) or [])
    if suite_is_green(rc, verdict, meta.get("halves")):
        meta["c4_mode"] = "strict"
        return True, verdict, meta
    meta["c4_mode"] = "baseline-differential"

    def refuse(why):
        meta["baseline_refused"] = why
        return False, verdict, meta

    # The differential covers the chunked half (by node id) and the invisible
    # half (by file). The deferred half names nothing a baseline could compare,
    # so it stays strict; a red domain half never reached here (suite_is_green
    # reports it without gating).
    halves = meta.get("halves")
    inv_red = _half_red(halves, "invisible")
    if not _verdict_trustworthy(verdict):
        return refuse("the adopt-commit run did not conclude (INVALID or no "
                      "verdict); its failures are not evidence")
    if "CLEAN" in verdict and not inv_red:
        return refuse("the chunked half is clean, so the red is in another half "
                      "that no baseline covers (deferred, or halves.jsonl unreadable)")
    if "GENUINE" in verdict and not post_failed:
        return refuse("GENUINE verdict but no FAILED/ERROR node id was read from "
                      "the chunk logs; cannot prove the reds are not new")
    if not halves or _half_red(halves, "deferred"):
        return refuse("a framework-owned half is red, or halves.jsonl is unreadable")
    if inv_red and not post_files:
        return refuse("a framework-owned half (invisible) is red and its failing "
                      "files could not be read from the run log; cannot prove "
                      "they are not new")

    base_log = log_path.with_name(log_path.stem + "-baseline" + log_path.suffix)
    b_rc, b_verdict, b_meta = verifier(project_root, pre_sha, base_log,
                                       agent=agent, collect_failures=True)
    b_meta = b_meta or {}
    meta["baseline_verdict"] = b_verdict
    if b_meta.get("daemon") is not None:
        meta["baseline_daemon"] = b_meta["daemon"]
    if not _verdict_trustworthy(b_verdict):
        return refuse("the pre-adopt baseline run did not conclude; there is "
                      "nothing to compare against")
    base_failed = set(b_meta.get("failed") or [])
    if "GENUINE" in b_verdict and not base_failed:
        return refuse("baseline GENUINE but no node id was read from its chunk "
                      "logs; cannot compare")
    base_files = set(b_meta.get("failed_files") or [])
    if inv_red:
        # "Green at baseline" and "unread" both leave base_files empty, so the
        # baseline's own halves must say which it was before an empty set counts.
        if not b_meta.get("halves"):
            return refuse("baseline halves.jsonl is unreadable; cannot tell "
                          "whether its invisible half was red")
        if _half_red(b_meta["halves"], "invisible") and not base_files:
            return refuse("baseline invisible half is red but no failing file was "
                          "read from its run log; cannot compare")
    gap = daemon_state_gap(meta.get("daemon"), b_meta.get("daemon"))
    if gap:
        # INVALID, not a refusal of the release: the two failing sets were taken
        # under different daemon state, so whatever they differ by is not evidence.
        meta["baseline_refused"] = gap
        return False, f"VERDICT: INVALID (daemon-state-differs) {gap}", meta
    new = sorted(post_failed - base_failed)
    new_files = sorted(post_files - base_files)
    meta["post_reds"] = len(post_failed)
    meta["baseline_reds"] = len(base_failed)
    note = (f"baseline differential: {len(post_failed)} red after adopt, "
            f"{len(base_failed)} red before, {len(new)} new")
    counted = new
    if new:
        counted, solo_note = _settle_new_reds(
            meta, new, project_root, adopt_sha, log_path, agent, soloer)
        note += solo_note
    meta["new_reds"] = counted[:50]
    if post_files or base_files:
        meta["post_red_files"] = len(post_files)
        meta["baseline_red_files"] = len(base_files)
        meta["new_red_files"] = new_files[:50]
        note += (f"; invisible half: {len(post_files)} red file(s) after, "
                 f"{len(base_files)} before, {len(new_files)} new")
    return (not counted and not new_files), f"{verdict} -- {note}", meta


def _settle_new_reds(meta, new, project_root, adopt_sha, log_path, agent, soloer):
    """Run the solo re-runs for `new`, record what they found in `meta`, and return
    (the ids that stay counted, the sentence for the verdict).

    Fail-closed at the seam: a soloer that raises is a reading of nothing, so every
    new red stays counted. A bug here may refuse an adoption; it may not pass one.
    """
    files = sorted({n.split("::", 1)[0] for n in new})
    solo_log = log_path.with_name(log_path.stem + "-solo" + log_path.suffix)
    try:
        solo = (soloer or solo_rerun_files)(project_root, adopt_sha, files, solo_log,
                                            agent=agent)
    except Exception as exc:
        solo = {"files": {}, "error": f"the solo re-run raised "
                                      f"{type(exc).__name__}: {str(exc)[:200]}"}
    s = settle_alone(new, solo)
    rows = (solo or {}).get("files") or {}
    file_errors = {rel: row["error"] for rel, row in sorted(rows.items())
                   if row.get("error")}
    meta["solo"] = {"files": len(files),
                    "ran": len(rows) - len(file_errors),
                    "markers": (solo or {}).get("markers"),
                    "daemon": (solo or {}).get("daemon"),
                    "error": (solo or {}).get("error"),
                    "file_errors": dict(list(file_errors.items())[:20])}
    meta["contention_reds"] = len(s["contention"])
    meta["contention"] = s["contention"][:50]
    meta["unresolved"] = [f"{i}: {w}" for i, w in s["unresolved"]][:50]
    note = (f"; solo re-run of {len(files)} file(s), one process each: "
            f"{len(s['contention'])} pass alone (contention, not counted), "
            f"{len(s['counted'])} counted ({len(s['also_red_alone'])} also red alone, "
            f"{len(s['unresolved'])} unresolved, {len(s['not_rerun'])} not re-run)")
    return s["counted"], note


# ------------------------------------------------------------ orchestration

def build_plan(*, project_root: Path, source_repo: Path, agent: str | None,
               script_dir: Path, world_dir: Path, skip_quiesce: bool = False) -> dict:
    """The --plan dry-run. Reads everything, writes nothing, copies nothing."""
    report = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "project_root": str(project_root),
        "source_repo": str(source_repo),
        "agent": agent,
        "steps": [],
        "blockers": [],
        "proceed": False,
    }

    def step(name, ok, **kw):
        row = {"step": name, "ok": bool(ok)}
        row.update(kw)
        report["steps"].append(row)
        return row

    # C6 fail-closed: if the source cannot be read, adoption does NOT start.
    if not (source_repo / ".git").exists():
        step("source-repo", False, detail=f"no git repo at {source_repo}")
        report["blockers"].append("source-unreadable")
        return report
    step("source-repo", True, detail=str(source_repo))

    if git(project_root, "rev-parse", "-q", "--verify", "HEAD")[0] != 0:
        step("deployment-in-git", False,
             detail="this deployment is not a git repository with a commit, and an update needs one: git keeps your own "
                    "changes and takes a bad release back. Run `git init` and commit everything; give it the releases "
                    "(git remote add framework <the staging repo's URL>; git fetch framework --tags); then run the "
                    "update-framework skill, which merges a release in place")
        report["blockers"].append("deployment-not-in-git")
        return report

    # rb-4716: fetch BEFORE any staleness conclusion.
    rc, _, err = fetch_tags(source_repo)
    step("fetch-tags", rc == 0, rc=rc, detail=err[:200] if err else "")
    if rc != 0:
        # Fail-closed and non-escalating: keep running the installed tag.
        report["blockers"].append("fetch-failed")
        return report

    tags = list_tags(source_repo)
    newest = newest_tag(tags)
    installed_path = world_dir / "installed-release.yaml"
    installed_doc = parse_installed_release(
        installed_path.read_text(encoding="utf-8", errors="replace")
        if installed_path.exists() else "")
    installed = installed_doc.get("installed_tag")
    held = tree_version(project_root)
    if held and held != installed and tag_sha(source_repo, held):
        # A `git revert` of an adoption takes the files back and leaves the record, and a copy
        # made by hand never had one: the files say what is installed.
        step("installed-release", True, detail=f"the record says {installed}, the files here are {held}")
        installed = held
    status = tag_status(installed, newest)
    rc, log, _ = git(project_root, "log", "--format=%h %s", "HEAD")
    if status == "newer-available" and rc == 0:
        lines = log.splitlines()
        undone = [l.split()[0] for l in lines if l.split(" ", 1)[-1] == f'Revert "{_ADOPT_SUBJECT}{newest}"']
        if undone or any(l.split(" ", 1)[-1] == f"{_ADOPT_SUBJECT}{newest}" for l in lines):
            # Adopted once and left: not taken again by itself, or every scheduled check would.
            status = "stepped-back"
            report["detail"] = (f"this deployment went back from {newest} to {installed} and stays there until a newer "
                                f"release" + (f"; to take it again: git revert {undone[0]}" if undone else ""))
    step("tag-compare", status in ("newer-available", "current", "ahead", "unknown-installed", "stepped-back"),
         installed_tag=installed, newest_tag=newest, status=status, tags_seen=len(tags))
    report["installed_tag"] = installed
    report["newest_tag"] = newest
    report["tag_status"] = status

    if status == "no-source":
        report["blockers"].append("no-adoptable-tag")
        return report
    if status == "current":
        report["detail"] = "already on the newest tag; nothing to adopt"
        report["proceed"] = False
        return report
    if status == "stepped-back":
        return report

    # C5 quiesce half 2 -- disjointness. (Half 1, the liveness probe, is the
    # OPERATOR's call and is surfaced rather than auto-decided: concluding a
    # partner is dormant needs the multi-signal probe, never this script.)
    incoming = range_files(source_repo, installed, newest) if installed else []
    dirty = dirty_files(project_root)
    clash = disjoint(dirty, incoming)
    step("disjointness", not clash, dirty=len(dirty), incoming=len(incoming),
         intersection=clash)
    if clash:
        report["blockers"].append("dirty-incoming-intersection")

    if not skip_quiesce:
        step("quiesce-liveness", True,
             detail="OPERATOR CHECK, not automated: run "
                    "`liveness-check.sh --agent <agent> --json` and require "
                    "`dormant`; never conclude from a stale last_active alone")

    # C2 -- the drift gate, delegated to the shared reconciler.
    decisions_path = world_dir / "promotion-decisions.yaml"
    decisions = parse_decisions(
        decisions_path.read_text(encoding="utf-8", errors="replace")
        if decisions_path.exists() else "")
    # g-393-20: the import-closure check reads every keep-prod-ahead row at the TARGET's version
    kept = sorted({str(r["path"]) for r in decisions if r.get("class") == CLASS_KEEP_PROD_AHEAD})
    pf_rc, preflight = run_preflight(source_repo, project_root, script_dir, kept=kept)
    if preflight is None:
        step("preflight", False, rc=pf_rc, detail="preflight emitted no parseable JSON")
        report["blockers"].append("preflight-unreadable")
        return report
    step("preflight", pf_rc in (0, 2), rc=pf_rc, verdict=preflight.get("verdict"))
    if installed:
        # The preflight reads "edited here" off commit dates, so a deployment that committed its copy after the
        # release's last edit of a file had that file flagged. One that is byte for byte the installed release's
        # holds no work of this deployment and needs no decision.
        ours = files_as_in(project_root, collect_flagged(preflight), source_repo, installed)
        for bucket in (*BLOCKING_BUCKETS, "kernel_up_conflict"):
            rows = preflight.get(bucket)
            if isinstance(rows, dict):
                preflight[bucket] = {k: v for k, v in rows.items() if k not in ours}
            elif rows:
                preflight[bucket] = [r for r in rows if r not in ours]
        step("unmodified-since-installed", True, not_drift=len(ours), release=installed)

    gate = gate_drift(preflight, decisions)
    report["gate"] = gate
    step("decision-registry", gate["proceed"],
         registry_rows=len(decisions), **{k: gate[k] for k in
         ("flagged", "unregistered", "kernel_escalate", "grafts", "back_ported")})
    report["blockers"].extend(gate["blockers"])

    # g-393-20 -- import closure: a copied .py must not die at import on the target. A keep row
    # keeps only what the adopt re-grafts (a flagged path with a row); any other row is copied like
    # a path with none, so when a row is not a graft the result above read the wrong version of it
    # and the check runs again with the grafts alone. A missing result blocks: it did not run.
    closure_src = preflight
    if set(kept) - set(gate["grafts"]):
        _, closure_src = run_preflight(source_repo, project_root, script_dir, kept=gate["grafts"])
    ic = (closure_src or {}).get("import_closure")
    ic_ok = isinstance(ic, dict) and ic.get("ok") is True
    ic = ic if isinstance(ic, dict) else {}
    step("import-closure", ic_ok, taken=ic.get("taken_count"),
         unresolved=[f"{r['file']}:{r['line']} needs {r['provider']}"
                     + (" (kept by a keep-prod-ahead row)" if r.get("keep_row") else "")
                     for r in ic.get("unresolved_imports", [])][:20],
         unparseable=[f"{r['file']}: {r['reason']}" for r in ic.get("unparseable_files", [])][:20],
         **({} if ic else {"detail": "the preflight returned no import_closure result: the check did not run"}))
    if not ic_ok:
        report["blockers"].append("import-closure")

    # addendum b -- seed delta.
    if installed:
        delta = seed_delta(show_file(source_repo, installed, SEED_FILE),
                           show_file(source_repo, newest, SEED_FILE))
    else:
        delta = []
    report["seed_delta"] = delta
    step("seed-delta", True, new_records=len(delta),
         detail="each new record is filed in the adopting Mind's own aspirations "
                "or explicitly declined with a reason -- silence is not a decision")

    # addendum d -- daemon recycle predicate.
    recycle = needs_daemon_recycle(incoming)
    report["daemon_recycle_required"] = recycle
    step("daemon-recycle-check", True, required=recycle,
         detail="core/config/** is read by the daemon at runtime but is absent "
                "from mind-api-code-changed.sh's predicate (addendum d)")

    report["rollback"] = {
        "source_sha": installed_doc.get("source_sha"),
        "command": f"git revert --no-edit \"$(git log -1 --format=%H --fixed-strings --grep='{_ADOPT_SUBJECT}{newest}')\"; "
                   "bash core/scripts/mind-api-start.sh --restart",
        "note": "prefer the RELEASES.json entry's own rollback_recipe when it carries one",
    }
    report["proceed"] = not report["blockers"]
    return report


def render_plan(report: dict) -> str:
    L = []
    L.append("═══ FRAMEWORK PULL — PLAN (dry run, nothing copied) ═══")
    L.append(f"source   : {report.get('source_repo')}")
    L.append(f"target   : {report.get('project_root')}")
    L.append(f"installed: {report.get('installed_tag')}   newest: {report.get('newest_tag')}"
             f"   status: {report.get('tag_status')}")
    L.append("")
    for s in report.get("steps", []):
        mark = "ok  " if s.get("ok") else "STOP"
        extra = {k: v for k, v in s.items() if k not in ("step", "ok")}
        L.append(f"  [{mark}] {s['step']}" + (f"  {json.dumps(extra, default=str)}" if extra else ""))
    gate = report.get("gate")
    if gate and gate.get("flagged"):
        L.append("")
        L.append(f"  drift flagged {len(gate['flagged'])} file(s):")
        for k in ("unregistered", "kernel_escalate", "grafts", "back_ported"):
            if gate.get(k):
                L.append(f"    {k}: {', '.join(gate[k])}")
    if report.get("seed_delta"):
        L.append("")
        L.append(f"  seed-delta: {len(report['seed_delta'])} new record(s) to file or decline")
    L.append("")
    if report.get("blockers"):
        L.append(f"VERDICT: BLOCKED — {', '.join(report['blockers'])}")
        L.append("The Mind keeps running its installed tag, which is a correct and safe state.")
    elif report.get("tag_status") == "current":
        L.append("VERDICT: CURRENT — already on the newest tag; nothing to adopt.")
    elif report.get("tag_status") == "stepped-back":
        L.append(f"VERDICT: STEPPED BACK — {report['detail']}.")
    else:
        L.append("VERDICT: CLEAR TO ADOPT")
    return "\n".join(L)


# --------------------------------------------------------------- adopt side

def framework_paths(script_dir: Path) -> list:
    """The copy set, READ FROM promotion-preflight.py rather than re-declared.

    Forking this list is the exact defect the goal forbids ("MUST reuse ...
    extend, never fork a parallel reconciler"): a second copy drifts silently
    the first time someone adds a framework path, and the parity test that
    guards the manifest would never see it.
    """
    text = (script_dir / "promotion-preflight.py").read_text(encoding="utf-8",
                                                             errors="replace")
    m = re.search(r"^FRAMEWORK_PATHS = \[(.*?)^\]", text, re.S | re.M)
    if not m:
        raise RuntimeError("FRAMEWORK_PATHS not found in promotion-preflight.py")
    return re.findall(r'"([^"]+)"', m.group(1))


def copy_tree(src: Path, dst: Path) -> int:
    """Copy a framework path, replacing the destination. Returns files written."""
    import shutil
    if not src.exists():
        return 0
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return 1
    n = 0
    for s in src.rglob("*"):
        if s.is_dir():
            continue
        rel = s.relative_to(src)
        d = dst / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, d)
        n += 1
    return n


def rollback(project_root: Path, source_sha: str, restart=None,
             script_dir: Path = None) -> dict:
    """C4 rollback: undo the FRAMEWORK, never the whole tree, then recycle.

    `restart` is injectable so a test can exercise the ROLLBACK PATH without a
    live daemon (g-360-02) -- that goal requires this path be exercised, not
    documented.

    WHY THIS IS NOT 'git reset --hard' (g-360-17). The adopting Mind is usually
    LIVE, and its loop writes its governed stores -- the goal queue, the
    changelog, the journal -- continuously through the ~40-minute C4 suite. A
    whole-tree hard reset discards every one of those uncommitted writes along
    with the framework it meant to undo: work the adoption never touched and
    has no business destroying. Measured 2026-09-02 on zc-03 (g-360-17): the
    plan reported 3 dirty tracked store files, proceeded because they were
    disjoint from the incoming set, and a red or voided verdict would have
    taken them. guard-5846 carries the incident.

    So the undo is SCOPED: move HEAD back with `--soft` (which touches neither
    the index nor the working tree), then restore ONLY the framework paths from
    `source_sha`. Anything outside that set -- every store, every agent dir --
    is left exactly as the loop left it. The path set is read from
    promotion-preflight.py via framework_paths(), never re-declared here.
    """
    out = {"source_sha": source_sha, "reset_rc": None, "restarted": False}
    if not source_sha:
        out["error"] = "no source_sha recorded; cannot roll back automatically"
        return out
    if script_dir is None:
        script_dir = project_root / "core/scripts"
    try:
        wanted = framework_paths(script_dir)
    except Exception as exc:
        # Without the path set a SCOPED undo is impossible, and the unscoped
        # one is the thing this function exists to stop doing. Refuse loudly
        # rather than silently widening the blast radius back to the tree.
        out["error"] = f"cannot resolve framework paths, refusing to roll back: {exc}"
        return out

    # --soft: HEAD moves, index and working tree do NOT. A caller asserting
    # HEAD == pre_sha still sees what it expects; a store write made during the
    # suite is still on disk.
    _, head_before, _ = git(project_root, "rev-parse", "HEAD")
    rc, _, err = git(project_root, "reset", "--soft", source_sha)
    out["reset_rc"] = rc
    if err:
        out["reset_stderr"] = err[:300]
    if rc != 0:
        return out

    # Restore the framework paths that EXISTED at source_sha, and remove the
    # ones the adoption ADDED. Splitting them is not defensive padding: one
    # pathspec absent at that sha makes `git checkout` fail for the whole
    # batch and restore NOTHING (the guard-5011 shape, one command over).
    present, added = [], []
    for rel in wanted:
        if git(project_root, "cat-file", "-e", f"{source_sha}:{rel}")[0] == 0:
            present.append(rel)
        elif (project_root / rel).exists():
            added.append(rel)
    if present:
        rc_r, _, err_r = git(project_root, "checkout", source_sha, "--", *present)
        if rc_r != 0:
            out["restore_error"] = f"checkout rc={rc_r}: {err_r[:200]}"
            return out

    # `git checkout <sha> -- <root>` restores what the sha HAD and never deletes
    # what it did not (guard-1340), so a file the adoption added INSIDE a root
    # that existed here survives the restore above as a staged add. g-358-237:
    # 904 of them after the first real rollback. The set is read from the
    # COMMITS (source_sha..head_before, tree to tree), never from the index: a
    # `diff --cached` would also name a new framework file somebody else has
    # staged in this shared checkout, and removing that is not an undo of this
    # adoption. Batched because 900 pathspecs overflow the Windows command line.
    rc_s, added_raw, err_s = git(project_root, "diff", "--name-only",
                                 "--diff-filter=A", "-z", source_sha, head_before,
                                 "--", *wanted)
    if rc_s != 0:
        out["restore_error"] = f"added-file scan rc={rc_s}: {err_s[:200]}"
        return out
    added_files = [f for f in added_raw.split("\0") if f]
    i = 0
    while i < len(added_files):
        batch, size = [], 0
        while i < len(added_files) and len(batch) < 500 and size < 12000:
            batch.append(added_files[i])
            size += len(added_files[i]) + 1
            i += 1
        rc_f, _, err_f = git(project_root, "rm", "-f", "--quiet", "--ignore-unmatch",
                             "--", *batch)
        if rc_f != 0:
            out["restore_error"] = f"rm of added files rc={rc_f}: {err_f[:200]}"
            return out
    out["framework_added_files_removed"] = len(added_files)

    if added:
        # --ignore-unmatch: the file pass above has usually removed every tracked
        # file under a root the adoption created, and `git rm` then reports the
        # root as matching nothing (rc 128).
        rc_d, _, err_d = git(project_root, "rm", "-rf", "--quiet", "--ignore-unmatch",
                             "--", *added)
        if rc_d != 0:
            out["restore_error"] = f"rm rc={rc_d}: {err_d[:200]}"
            return out
    out["framework_paths_restored"] = len(present)
    out["framework_paths_removed"] = len(added)
    if restart is None:
        restart = _default_restart
    try:
        out["restarted"] = bool(restart(project_root))
    except Exception as exc:  # pragma: no cover
        out["restart_error"] = str(exc)
    return out


def _default_restart(project_root: Path) -> bool:
    try:
        p = subprocess.run(
            [BASH, (project_root / "core/scripts/mind-api-start.sh").as_posix(),
             "--restart"], capture_output=True, text=True, timeout=300)
        return p.returncode == 0
    except Exception:  # pragma: no cover
        return False


# `--no-verify` skips pre-commit and commit-msg and NOT post-commit, which is the
# hook that restarts the daemon after a daemon-code commit. g-358-237: the adopt
# commit (120 daemon-code files) fired it and the restart landed 4-17 s later,
# under the verify's refusal check. The executor owns the recycle for its own
# commits (adopt() below), so they fire no hook at all.
_NO_HOOKS = ("-c", f"core.hooksPath={os.devnull}")
_ADOPT_SUBJECT = "chore: adopt framework "  # + the tag; build_plan reads a step back off it


def adopt(*, project_root: Path, source_repo: Path, newest: str, plan: dict,
          world_dir: Path, verify=None, restart=None, pusher=None,
          copier=None, c4_baseline: bool = False) -> dict:
    """Execute the adoption: graft -> copy -> commit -> verify -> adopt/rollback.

    Every side-effecting collaborator is injectable so the RED path (verify
    fails -> rollback) is testable without a 30-minute suite or a live daemon.
    """
    script_dir = Path(__file__).resolve().parent
    result = {"tag": newest, "adopted": False, "rolled_back": False, "steps": []}

    def step(name, ok, **kw):
        row = {"step": name, "ok": bool(ok)}
        row.update(kw)
        result["steps"].append(row)

    pre_rc, pre_sha, _ = git(project_root, "rev-parse", "HEAD")
    if pre_rc != 0:
        step("pre-adopt-sha", False)
        return result
    result["pre_adopt_sha"] = pre_sha
    step("pre-adopt-sha", True, sha=pre_sha)

    gate = plan.get("gate") or {}
    grafts = list(gate.get("grafts") or [])
    # keep-prod-ahead content is captured BEFORE the copy and re-applied as an
    # explicit commit AFTER it, so prod content is never clobbered even
    # transiently (the leg-2 pattern the live run proved necessary).
    graft_blobs = {}
    for rel in grafts:
        f = project_root / rel
        if f.exists():
            graft_blobs[rel] = f.read_bytes()
    step("capture-grafts", True, count=len(graft_blobs))

    # Materialise the tag without disturbing the source checkout.
    import tempfile, shutil as _shutil
    wt = Path(tempfile.mkdtemp(prefix="framework-pull-wt-"))
    rc, _, err = git(source_repo, "-c", "core.longpaths=true", "worktree", "add",
                     "--detach", str(wt), newest, timeout=600)
    if rc != 0:
        step("worktree-at-tag", False, rc=rc, detail=err[:300])
        _shutil.rmtree(wt, ignore_errors=True)
        return result
    step("worktree-at-tag", True, path=str(wt))

    # `--no-verify` on both commits below is DELIBERATE and is not a guard-901
    # bypass. The githook chain gates AUTHORING ("does this edit meet our
    # standards"); an adoption INSTALLS content that was already authored and
    # already gated upstream. Running author-side gates at install time is a
    # category error -- the hot-path size budget in particular refuses growth,
    # so a legitimate upstream adoption would wedge half-copied with no commit.
    # The install-side gate is C4 verify + rollback below, which is stronger.
    failure = None
    try:
        # CHECKPOINT the dirty TRACKED files before anything touches the tree
        # (g-360-17). The plan's disjointness step REPORTS them and proceeds --
        # correctly, since disjoint work cannot be clobbered by the copy -- but
        # "not clobbered by the copy" is not "safe": a red or voided verdict
        # sends the tree through rollback(), and until this commit exists that
        # uncommitted work has no anchor to come back to. Committing it here
        # gives it one. `--no-verify` for the same install-time reason as the
        # two commits below.
        rc_s, st_s, _ = git(project_root, "status", "--porcelain")
        dirty = []
        if rc_s == 0:
            for line in st_s.splitlines():
                # SPLIT, never a fixed offset. git() strips stdout, so the
                # leading space of a " M path" status is already gone on the
                # first line and present on the rest -- a line[3:] slice ate a
                # character off the path and git refused the pathspec rc=128
                # (measured while writing this). split(None, 1) reads both
                # shapes and leaves paths containing spaces intact.
                parts = line.strip().split(None, 1)
                if len(parts) != 2 or parts[0] == "??":
                    continue          # untracked: nothing to anchor, leave it
                rel = parts[1]
                if " -> " in rel:     # rename -- the destination is the file
                    rel = rel.split(" -> ", 1)[1]
                dirty.append(rel.strip().strip('"'))
        if dirty:
            rc_k, _, err_k = git(project_root, "add", "--", *dirty)
            if rc_k == 0 and git(project_root, "diff", "--cached",
                                 "--name-only")[1].strip():
                rc_k, _, err_k = git(
                    project_root, *_NO_HOOKS, "commit", "-m",
                    f"chore(pull): checkpoint {len(dirty)} dirty file(s) "
                    f"before adopting {newest}", "--no-verify")
            if rc_k != 0:
                failure = f"checkpoint commit failed rc={rc_k}: {err_k[:200]}"
        step("checkpoint-dirty", failure is None, files=len(dirty))

        if copier is None:
            copier = copy_tree
        written = 0
        for rel in framework_paths(script_dir):
            written += copier(wt / rel, project_root / rel)
        step("copy-framework", True, files=written)

        for rel, blob in graft_blobs.items():
            f = project_root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(blob)
        if graft_blobs:
            rc_g, _, err_g = git(project_root, "add", "--", *graft_blobs.keys())
            if rc_g != 0:
                failure = f"re-graft add failed rc={rc_g}: {err_g[:200]}"
            elif git(project_root, "diff", "--cached", "--name-only")[1].strip():
                rc_g, _, err_g = git(
                    project_root, *_NO_HOOKS, "commit", "-m",
                    f"chore(pull): re-graft {len(graft_blobs)} keep-prod-ahead "
                    f"file(s) before adopting {newest}", "--no-verify")
                if rc_g != 0:
                    failure = f"re-graft commit failed rc={rc_g}: {err_g[:200]}"
            # else: the graft content already equals HEAD, so the restore was a
            # no-op and there is nothing to commit. That is the COMMON case --
            # keep-prod-ahead content is prod-ahead precisely because it is
            # already committed here -- so treating the empty commit as a
            # failure would refuse every ordinary re-graft.
        step("re-graft", failure is None, count=len(graft_blobs))

        if failure is None:
            # The files an adoption keeps whole (the re-graft above) are brought up to this release
            # BEFORE the staging below, so the adopt commit carries them and the verify exercises them.
            # A refused step is shown, never a reason to roll back: it left its files as they were.
            migration = migrate_deployment(project_root, world_dir)
            refused = [r["step"] for r in migration if r["status"] == "refused"]
            step("deployment-migrate", not refused,
                 changed=[r["step"] for r in migration if r["status"] == "changed"], refused=refused,
                 detail="; ".join(f"{r['step']}: {r['detail']}" for r in migration
                                  if r["status"] in ("changed", "refused")))

        if failure is None:
            # Stage only the framework paths that EXIST here. ONE absent
            # pathspec makes `git add` abort rc=128 and stage NOTHING -- not
            # even the paths that do exist -- and the commit then fails "nothing
            # added to commit". Unchecked, that reported a clean adoption while
            # committing zero files, and any target without `mind_api/` (the
            # fresh-world pull case) hit it every time. Measured, not inferred.
            wanted = framework_paths(script_dir)
            stage = [r for r in wanted if (project_root / r).exists()]
            absent = [r for r in wanted if r not in stage]
            rc_a, _, err_a = ((0, "", "") if not stage else
                              git(project_root, "add", "-A", "--", *stage))
            if rc_a != 0:
                failure = f"adopt add failed rc={rc_a}: {err_a[:200]}"
            else:
                staged = bool(git(project_root, "diff", "--cached",
                                  "--name-only")[1].strip())
                if written and not stage:
                    # The copier wrote files yet not one framework path exists
                    # here -- contradictory, since the copier writes INTO those
                    # very paths. Deliberately NOT keyed on `staged`: a copy can
                    # legitimately stage nothing when the incoming content
                    # already equals HEAD, or when a re-graft restores it (both
                    # measured). `written` counts bytes copied, NOT files that
                    # differ from HEAD, and conflating the two rejects ordinary
                    # no-op adoptions.
                    failure = (f"copied {written} file(s) but no framework path "
                               f"exists in the target (absent={absent})")
                elif not staged:
                    step("adopt-commit", True, no_changes=True,
                         staged_paths=len(stage), skipped_absent=absent)
                else:
                    rc_c, _, err_c = git(
                        project_root, *_NO_HOOKS, "commit", "-m",
                        f"{_ADOPT_SUBJECT}{newest}", "--no-verify")
                    if rc_c != 0:
                        failure = f"adopt commit failed rc={rc_c}: {err_c[:200]}"
                    else:
                        step("adopt-commit", True, staged_paths=len(stage),
                             skipped_absent=absent)
        if failure:
            step("adopt-commit", False, detail=failure)
    finally:
        git(source_repo, "-c", "core.longpaths=true", "worktree", "remove", "--force",
            str(wt), timeout=300)
        _shutil.rmtree(wt, ignore_errors=True)

    if failure:
        # Never run a 32-minute verify over a tree whose adopt did not land,
        # and never leave the half-applied copy behind.
        result["error"] = failure
        result["rollback"] = rollback(project_root, pre_sha, restart=restart,
                                  script_dir=script_dir)
        result["rolled_back"] = True
        return result

    # C4 -- verify on THIS box, PINNED. Never set verified: true without a
    # clean verdict, and never run the verify on the live tree: the adopting
    # Mind's own loop moves HEAD under a ~40-minute suite, which returns
    # tree-moved and drives rollback() over work the adoption never touched
    # (guard-5846; see verify_in_worktree for the measurement).
    agent = os.environ.get("MIND_AGENT") or "unknown"
    _, adopt_sha, _ = git(project_root, "rev-parse", "HEAD")
    result["verify_sha"] = adopt_sha
    if verify is None:
        # The log path is under project_root, i.e. OUTSIDE the verify worktree
        # -- a log written inside it wedges the teardown (guard-5842).
        log = project_root / "agents" / agent / "temp" \
              / f"framework-pull-verify-{newest}.log"

        def verify(root=project_root, _log=log, _sha=adopt_sha, _agent=agent,
                   _pre=pre_sha, _baseline=c4_baseline):
            if _baseline:
                return verify_with_baseline(root, _sha, _pre, _log, agent=_agent)
            rc, verdict, meta = verify_in_worktree(root, _sha, _log, agent=_agent)
            return (suite_is_green(rc, verdict, meta.get("halves")), verdict, meta)
    # The daemon is stopped INSIDE the verify (quiesce_daemon) and the commits
    # above fired no post-commit recycle, so putting it back on the adopted (or
    # restored) tree is the executor's job: note whether there was one to put back.
    daemon_up = daemon_listening_port(project_root) is not None
    outcome = verify()
    # Injected verifies (the RED-path tests) return the 2-tuple this signature
    # has always had; the pinned default adds a third element. Accept both so a
    # collaborator written against the old contract keeps working.
    if len(outcome) == 3:
        green, verdict, vmeta = outcome
    else:
        green, verdict = outcome
        vmeta = {}
    step("verify", green, verdict=verdict, sha=adopt_sha,
         worktree=vmeta.get("worktree"), halves=vmeta.get("halves"),
         **{k: vmeta[k] for k in ("c4_mode", "post_reds", "baseline_reds",
                                  "new_reds", "post_red_files", "baseline_red_files",
                                  "new_red_files", "baseline_refused", "daemon",
                                  "baseline_daemon", "contention_reds", "contention",
                                  "unresolved", "solo", "bridge") if k in vmeta})

    if not green:
        result["rollback"] = rollback(project_root, pre_sha, restart=restart,
                                  script_dir=script_dir)
        result["rolled_back"] = True
        step("rollback", bool(result["rollback"].get("reset_rc") == 0))
        return result

    sha = tag_sha(source_repo, newest)
    doc = {
        "installed_tag": newest,
        "adopted_at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "adopted_from": os.environ.get("MIND_UPSTREAM", "claude-mind"),
        "source_sha": sha,
        "verified": True,
    }
    if vmeta.get("c4_mode") == "baseline-differential":
        # The audit trail must not read like a strict pass (pull-promotion.md,
        # "C4 baseline differential"): `verified` alone cannot tell them apart.
        doc["c4_mode"] = "baseline-differential"
        doc["baseline_reds"] = vmeta.get("baseline_reds")
        if "baseline_red_files" in vmeta:
            doc["baseline_red_files"] = vmeta["baseline_red_files"]
        if vmeta.get("contention_reds"):
            # Reds the adoption was NOT held to because each passed alone
            # (g-374-666): a concession, so it is on the durable record too.
            doc["contention_reds"] = vmeta["contention_reds"]
    world_dir.mkdir(parents=True, exist_ok=True)
    (world_dir / "installed-release.yaml").write_text(render_installed_release(doc),
                                                      encoding="utf-8")
    step("record-installed-release", True, **doc)

    # Multi-clone deployments converge only through the remote.
    if pusher is None:
        def pusher(root=project_root):
            return git(root, "push")[0] == 0
    result["pushed"] = bool(pusher())
    step("push", result["pushed"])

    if plan.get("daemon_recycle_required") or daemon_up:
        r = restart or _default_restart
        result["restarted"] = bool(r(project_root))
        step("daemon-recycle", result["restarted"])

    result["adopted"] = True
    return result


def render_adopt(result: dict) -> str:
    L = ["═══ FRAMEWORK PULL — ADOPT ═══", f"tag: {result.get('tag')}"]
    for s in result.get("steps", []):
        mark = "ok  " if s.get("ok") else "FAIL"
        extra = {k: v for k, v in s.items() if k not in ("step", "ok")}
        L.append(f"  [{mark}] {s['step']}" + (f"  {json.dumps(extra, default=str)}" if extra else ""))
    if result.get("rolled_back"):
        L.append("VERDICT: ROLLED BACK — verify was not clean; tree reset to "
                 f"{result.get('pre_adopt_sha')}")
    elif result.get("adopted"):
        L.append("VERDICT: ADOPTED and verified")
    else:
        L.append("VERDICT: NOT ADOPTED")
    return "\n".join(L)


def resolve_source_repo(project_root: Path, explicit: "str | None") -> "Path | None":
    """The upstream clone to adopt FROM, resolved so the caller need not remember
    the path (the gap that sent an agent web-searching for its own framework).

    Priority: explicit --source-repo > FRAMEWORK_SOURCE_REPO (env, then the bound
    agent's local-paths.conf) > the conventional sibling clone ``../claude-mind``
    when it is a real git repo. Returns None only when nothing resolves, so main()
    can print guidance instead of a bare argparse error.
    """
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("FRAMEWORK_SOURCE_REPO", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    try:
        from _paths import _read_local_paths
        conf_val = str((_read_local_paths() or {}).get("FRAMEWORK_SOURCE_REPO", "")).strip()
    except Exception:
        conf_val = ""
    if conf_val:
        return Path(conf_val).expanduser().resolve()
    for sibling in sorted(project_root.parent.glob("[Cc]laude-[Mm]ind")):  # `git clone` keeps the repository's own case
        if (sibling / ".git").exists() and sibling.resolve() != project_root.resolve():
            return sibling.resolve()
    return None


def migrate_deployment(project_root: Path, world_dir: Path) -> list:
    """Bring this deployment's own files up to the release just installed (deployment_migrate.py).

    An install keeps a few files whole because each holds content only this deployment owns
    (.claude/settings.json, the Gate D corpus's home, the git attribute routes). When a release
    changes what such a file must carry, this makes that change once instead of a hand edit at
    every release. Returns the step rows; never raises and never undoes an install: an exception
    comes back as one refused row, and `bash core/scripts/deployment-migrate.sh --apply` finishes
    what is left.
    """
    try:
        import deployment_migrate
        return deployment_migrate.migrate(project_root, world_dir, apply=True)
    except Exception as exc:  # noqa: BLE001 -- the install stands whatever happens here
        return [{"step": "migrate", "status": "refused", "files": [],
                 "detail": f"{type(exc).__name__}: {exc}"}]


def record_installed(*, project_root: Path, world_dir: Path, tag: str,
                     verified: bool, adopted_from: "str | None" = None) -> dict:
    """Write world/installed-release.yaml for a GIT-FED deployment (C3, §h).

    The transplant path records this inside adopt(). A checkout that receives
    the framework over git (its own repo carries the v* tags, `origin` is the
    staging repo) has no adopt() step, and the L1 path hook refuses a
    hand-Written NEW top-level world file -- so this is the one writer for that
    shape. The tag must resolve in project_root: an unknown tag is an error,
    never a silent record.
    """
    sha = tag_sha(project_root, tag)
    if not sha:
        return {"ok": False,
                "error": f"tag {tag!r} does not resolve in {project_root}"}
    held = tree_version(project_root)
    if held and held != tag:
        return {"ok": False, "error": f"the files here are {held}, not {tag}: nothing recorded. Merge it first "
                                      "(core/scripts/framework-merge.sh)"}
    doc = {
        "installed_tag": tag,
        "adopted_at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "adopted_from": adopted_from or os.environ.get("MIND_UPSTREAM", "claude-mind"),
        "source_sha": sha,
        "verified": bool(verified),
    }
    world_dir.mkdir(parents=True, exist_ok=True)
    (world_dir / "installed-release.yaml").write_text(render_installed_release(doc),
                                                      encoding="utf-8")
    return {"ok": True, **doc, "migration": migrate_deployment(project_root, world_dir)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Framework-pull executor (pull-promotion.md). "
                    "Default mode is --plan: it never copies.")
    ap.add_argument("--source-repo", default=None,
                    help="path to the upstream clone to adopt FROM; if omitted, "
                         "resolved from FRAMEWORK_SOURCE_REPO (env or "
                         "local-paths.conf) then the sibling ../claude-mind")
    ap.add_argument("--plan", action="store_true",
                    help="dry run: full report, nothing copied (DEFAULT)")
    ap.add_argument("--adopt", action="store_true",
                    help="execute the adoption (requires a clear plan)")
    ap.add_argument("--c4-baseline", action="store_true",
                    help="with --adopt: C4 also passes when the post-adopt suite has no "
                         "failing test that the PRE-adopt tree on this box did not also "
                         "fail. Runs the suite a second time, on the pre-adopt commit, "
                         "only when the first run is red, and compares the invisible "
                         "half by file. A test that is new red is re-run alone first "
                         "and is not counted when it passes alone; two runs that saw "
                         "a different daemon state are INVALID. Default off (strict "
                         "C4). See pull-promotion.md, 'C4 baseline differential' and "
                         "'Solo re-run of the new reds'")
    ap.add_argument("--record-installed", metavar="TAG", default=None,
                    help="git-fed shape only (pull-promotion.md addendum h): record TAG "
                         "in world/installed-release.yaml and exit. TAG must resolve in "
                         "THIS checkout. Needs no source repo.")
    ap.add_argument("--verified", action="store_true",
                    help="with --record-installed: the C4 suite was green on this box")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT"))
    ap.add_argument("--project-root", default=None,
                    help="the deployment to plan/adopt INTO (default: the repo this "
                         "script lives in). Run the INCOMING release's executor with "
                         "--project-root <this-repo> so its own preflight gates the "
                         "adopt (pull-promotion.md C2); needs --world-dir")
    ap.add_argument("--world-dir", default=None,
                    help="the TARGET's world dir (installed-release.yaml, "
                         "promotion-decisions.yaml); required with a --project-root "
                         "other than this script's own repo")
    ap.add_argument("--skip-quiesce-note", action="store_true",
                    help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    script_dir = Path(__file__).resolve().parent
    own_root = script_dir.parent.parent
    project_root = (Path(args.project_root).expanduser().resolve()
                    if args.project_root else own_root)
    if args.world_dir:
        world_dir = Path(args.world_dir).expanduser().resolve()
    elif project_root != own_root:
        # g-115-10903: this script's own world holds ANOTHER deployment's
        # installed tag and decision registry. A plan built on them gates the
        # wrong target, and a keep-prod-ahead row the target registered would
        # never be read -- so refuse rather than guess.
        print("REFUSED: --project-root names another deployment, so pass "
              "--world-dir <that deployment's world dir>.", file=sys.stderr)
        return EXIT_BLOCKED
    else:
        try:
            from _paths import WORLD_DIR
            world_dir = Path(WORLD_DIR)
        except Exception:
            world_dir = project_root / "world"

    if args.record_installed:
        result = record_installed(project_root=project_root, world_dir=world_dir,
                                  tag=args.record_installed, verified=args.verified)
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        elif result.get("ok"):
            print(f"recorded {result['installed_tag']} ({result['source_sha'][:12]}) "
                  f"verified={result['verified']} -> "
                  f"{world_dir / 'installed-release.yaml'}")
            for row in result["migration"]:
                print(f"deployment-migrate: {row['step']}: {row['status']}: {row['detail']}")
        else:
            print(f"ERROR: {result['error']}", file=sys.stderr)
        if any(r["status"] == "refused" for r in result.get("migration", [])):
            print("WARNING: deployment-migrate refused a step and left its files as they were; fix what it "
                  "names, then run: bash core/scripts/deployment-migrate.sh --apply", file=sys.stderr)
        return EXIT_OK if result.get("ok") else EXIT_ERROR

    source_repo = resolve_source_repo(project_root, args.source_repo)
    if source_repo is None:
        print(
            "No source repo resolved. This script is the TRANSPLANT shape of the "
            "adopting side (pull-promotion.md addendum h): it copies framework "
            "files FROM a local clone of the staging framework repo INTO a "
            "deployment whose own repo carries no framework history.\n"
            "  - Pass --source-repo <path-to-staging-clone>, or set "
            "FRAMEWORK_SOURCE_REPO in <agent>/local-paths.conf.\n"
            "  - If THIS checkout carries the framework's v* tags (`git tag --list "
            "'v*'` is non-empty) it is GIT-FED: do NOT use this script to adopt. "
            "Run the update-framework skill, which merges the newest release tag "
            "in place and then records it here with --record-installed.\n"
            "  - Never web-search or hand-copy the framework. Read "
            "core/config/conventions/pull-promotion.md.",
            file=sys.stderr,
        )
        return EXIT_BLOCKED

    report = build_plan(project_root=project_root,
                        source_repo=source_repo,
                        agent=args.agent, script_dir=script_dir,
                        world_dir=world_dir,
                        skip_quiesce=args.skip_quiesce_note)

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(render_plan(report))

    if args.adopt:
        if not report.get("proceed"):
            # --adopt over a blocked plan is refused, loudly. Never adopt past
            # an unresolved exit 2 (C2).
            print("\nREFUSED: --adopt requires a clear plan. Resolve the blockers "
                  "above.", file=sys.stderr)
            return EXIT_BLOCKED
        result = adopt(project_root=project_root,
                       source_repo=source_repo,
                       newest=report["newest_tag"], plan=report,
                       world_dir=world_dir, c4_baseline=args.c4_baseline)
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print("\n" + render_adopt(result))
        if result.get("rolled_back"):
            return EXIT_ROLLED_BACK
        return EXIT_OK if result.get("adopted") else EXIT_BLOCKED

    return EXIT_BLOCKED if report.get("blockers") else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
