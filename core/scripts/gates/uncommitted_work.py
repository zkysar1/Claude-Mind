"""Uncommitted-work gate logic (pure-ish — explicit side effect on override).

Refuses goal closure when framework code is dirty in the repo. See the CLI
wrapper at core/scripts/uncommitted-work-gate.py for the original docstring
and the orphan-code-audit rationale.

Public API:
    evaluate(goal_id, override, repo_path, world_dir, agent_name) -> dict

Output dict shape (matches the legacy CLI's JSON payload byte-for-byte):
    {
      "would_block": bool,
      "dirty_framework_files": [str, ...],   # sorted, deduped, repo-relative
      "repo_path": str,
      "goal_id": str,
      "override_applied": str | None,
    }

Side effect:
    When `override` is a non-empty string AND dirty_framework_files is
    non-empty, this function appends one record to
    `<world_dir>/uncommitted-work-overrides.jsonl` via the shared
    `_fileops.locked_append_jsonl` primitive. The audit-log write is
    fail-open (errors print to stderr but never propagate).

    If `world_dir` is None (caller couldn't resolve WORLD_DIR), the
    override is still accepted at the gate level but no ledger entry is
    written — same fail-open behavior as the legacy CLI.

Daemon safety:
    - Reads no environment variables. MIND_AGENT is passed in via
      `agent_name`. WORLD_DIR is passed in via `world_dir`. The function
      is therefore safe to call from any daemon thread without racing
      on per-request state.
    - Imports `locked_append_jsonl` at module load. That import chain
      pulls in `_paths` which reads env vars at module-load time — but
      this gate doesn't consume any of those globals, so the daemon's
      single `_paths` import doesn't pollute per-request behavior here.
    - `subprocess.run(["git", ...])` runs as a child process and does
      not interact with daemon state.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional

# _fileops lives at core/scripts/_fileops.py — our parent dir. The CLI
# wrapper has sys.path set up to find it; daemon callers do too via
# `mind_api/src/file_locks.py`'s sys.path insertion.
from _fileops import locked_append_jsonl  # type: ignore
# Split-Repo Registry: ONE parse, shared with completed-not-committed-sweep.py
# (). Same sys.path story as _fileops above — both live in our parent.
from _spawn_failures import note_child_exit  # type: ignore
from _split_repo import is_split_repo, split_repo_names  # type: ignore


# Framework-code patterns — paths matching ANY of these regexes block
# the close. Anything else is treated as agent state churn and ignored.
# This list is the SINGLE SOURCE OF TRUTH; the CLI wrapper imports
# evaluate() from this module and does not duplicate the patterns.
# DO NOT copy this list elsewhere — extend HERE and callers see it.
FRAMEWORK_INCLUDE_PATTERNS = [
    re.compile(r"^core/scripts/.+\.(py|sh)$"),
    re.compile(r"^core/config/.+\.(yaml|md)$"),
    re.compile(r"^\.claude/skills/[^/]+/.+\.(py|sh|md)$"),
    re.compile(r"^\.claude/rules/.+\.md$"),
    re.compile(r"^CLAUDE\.md$"),
]


def _is_framework_code(path: str) -> bool:
    norm = path.replace("\\", "/")
    return any(p.match(norm) for p in FRAMEWORK_INCLUDE_PATTERNS)


def _parse_porcelain_line(line: str) -> Optional[str]:
    """Extract the path from a `git status --porcelain` line.

    Format: 2 status chars + space + path. For renames (R), the format
    is 'R  old -> new' -- we want the new path; a malformed line yields None.

    [UNVERIFIED -- model prior: porcelain parsing is a git CLI convention, not a
    measured fleet fact; no source token applies.]
    """
    if not line or len(line) < 4:
        return None
    rest = line[3:]
    if " -> " in rest:
        rest = rest.split(" -> ", 1)[1]
    return rest.strip().strip('"')


def get_dirty_framework_files(repo_path: Path) -> List[str]:
    """Return sorted/deduped list of dirty framework paths.

    Fail-open: subprocess errors → empty list (gate doesn't block when
    it can't probe).
    """
    try:
        # CRITICAL — --untracked-files=all preserves per-file rows for new
        # framework directories. See the legacy file's comment for why this
        # flag is load-bearing.
        result = subprocess.run(
            ["git", "-C", str(repo_path), "status", "--porcelain",
             "--untracked-files=all"],
            capture_output=True, text=True, timeout=15,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
        print(f"[uncommitted-gate] git status failed: {exc} — fail-open",
              file=sys.stderr)
        return []
    if result.returncode != 0:
        note_child_exit(result.returncode, "uncommitted-gate", ["git", "status"])
        print(f"[uncommitted-gate] git status rc={result.returncode}: "
              f"{result.stderr.strip()} — fail-open", file=sys.stderr)
        return []
    dirty = []
    for line in result.stdout.splitlines():
        path = _parse_porcelain_line(line)
        if path and _is_framework_code(path):
            dirty.append(path)
    return sorted(set(dirty))


def worker_unit_dirty(repo_path: Path, since_epoch: float, sids: set,
                      ledger: Optional[Path], slack_s: float = 60.0,
                      ledgers: Optional[Iterable[Optional[Path]]] = None
                      ) -> Dict[str, List[str]]:
    """The dirty framework files a WORKER unit left uncommitted ().

    A worker's completed deep close skipped this gate on the premise that worker-loop Phase 3.8
    had committed the unit's files, and nothing checked it: three of ten sampled worker closes
    (2026-12-05) landed with their change uncommitted on the Body's disk. Of
    get_dirty_framework_files (untracked files included), one last written at or after the claim
    (less `slack_s`) is the unit's `own`, unless the newest edit-log row since then names a
    session outside `sids`: that is a co-resident session's work, set aside as `peer`
    (guard-7750). A file written before the claim is another unit's leftover (`older`), and a
    deleted file has no mtime to place (`unknown_age`); neither is ever `own`. A missing or
    unreadable edit log sets nothing aside, so the mtime alone decides.

    CO-RESIDENT AGENTS (g-378-18291): `ledgers`, when given, are EVERY other agent's edit log on
    this box beside `ledger`. Two misattributions put a co-resident agent's files in `own` on a
    shared checkout (relay of g-374-16872, 2026-12-12): (1) bash-edit-record logs a neutral file
    whose mtime moved during any Bash call under that call's session with an empty goal_id, so a
    peer agent's Bash session is credited as the unit's; (2) a newest row with a BLANK sid names
    no session, so the mtime alone decided `own`. With `ledgers`, a file whose newest row ANYWHERE
    (this unit's ledger first, then the co-resident ones) names another session and a goal_id is a
    `peer`; and a newest row that is a Bash-recorder row — empty goal_id, or a `candidates` key
    the recorder writes when several in-flight windows credit the same mtime — never proves the
    unit wrote the file, so it is set aside as `unattributed` even when its sid names the unit.
    A row that names the unit's session AND a goal_id keeps the old `own` reading.
    """
    cut = since_epoch - slack_s
    out: Dict[str, List[str]] = {"own": [], "peer": [], "older": [],
                                 "unknown_age": [], "unattributed": []}
    fresh: List[str] = []
    for rel in get_dirty_framework_files(repo_path):
        try:
            mtime = (repo_path / rel).lstat().st_mtime
        except OSError:
            out["unknown_age"].append(rel)
            continue
        (fresh if mtime >= cut else out["older"]).append(rel)
    # newest row per file: (mtime, sid, goal_id, is_bash_row) — the newest wins; ties keep the
    # first-seen row (this unit's ledger is read first).
    latest: Dict[str, tuple] = {}   # file -> (mtime, sid, goal_id, is_bash_row)
    if fresh:
        wanted = set(fresh)
        paths: List[Optional[Path]] = []
        if ledger is not None:
            paths.append(ledger)
        if ledgers is not None:
            for p in ledgers:
                if p is not None:
                    paths.append(p)
        for lg in paths:
            try:
                with open(lg, "rb") as fh:
                    for raw in fh:
                        try:
                            row = json.loads(raw)
                        except ValueError:
                            continue
                        if not isinstance(row, dict):
                            continue
                        f, mt, sid = row.get("file"), row.get("mtime"), row.get("sid")
                        if not isinstance(f, str) or isinstance(mt, bool) or not isinstance(mt, (int, float)):
                            continue
                        f = f.replace("\\", "/")
                        if f not in wanted or mt < cut:
                            continue
                        g = row.get("goal_id")
                        goal_id = g.strip() if isinstance(g, str) else ""
                        sid_raw = row.get("sid")
                        sid_str = sid_raw.strip() if isinstance(sid_raw, str) else ""
                        # Bash-recorder row (): _bash_edit_record
                        # writes an empty goal_id plus either a `candidates`
                        # key (several in-flight windows credit the same mtime)
                        # or NO sid at all (attribute() returns "" when no
                        # window credits the write). The Write/Edit recorder
                        # (uncommitted-edits-record.sh) never writes a
                        # candidates key, and its goal_id is best-effort — empty
                        # on most rows, including worker Body edits ()
                        # — so an empty goal_id alone does NOT identify a
                        # Bash row: only the candidates key or the missing sid
                        # does. A row with a named sid and no goal_id keeps the
                        # pre-fix reading (a session outside sids is a peer).
                        is_bash = (isinstance(row.get("candidates"), list)
                                   or (not goal_id and not sid_str))
                        cur = latest.get(f)
                        if cur is None or mt > cur[0] or (mt == cur[0] and goal_id and not cur[2]):
                            # A tie in mtime keeps the row that carries a goal_id: a named
                            # Write/Edit attribution outranks a Bash-recorder row at the same
                            # second ().
                            latest[f] = (mt, sid.strip() if isinstance(sid, str) else "",
                                         goal_id, is_bash)
            except OSError:
                continue
    for rel in fresh:
        mt, sid, goal_id, is_bash = latest.get(rel, (cut, "", "", False))
        if is_bash:
            # Empty goal_id (bash-edit-record) or a candidates key: the row never proves this
            # unit wrote the file, whatever sid it carries ().
            out["unattributed"].append(rel)
        elif sid and sid not in sids:
            # The newest row names a session outside the unit's (): a co-resident
            # agent's work. When it also carries a goal_id the peer attribution is stronger
            # still, but either way it is not the unit's.
            out["peer"].append(rel)
        else:
            out["own"].append(rel)
    return out


def get_undelivered_framework_files(repo_path: Path) -> List[str]:
    """Framework paths committed locally but NOT yet on HEAD's upstream.

    This is the DELIVERY half of "commit and push after every framework
    change". `get_dirty_framework_files` above enforces only the commit half,
    which is why the gate's own rationale block (the 2026-05-07 orphan-code
    audit: goals "status=completed ... but never shipped to git") stayed only
    half-enforced for ~3 months. A commit that is never pushed is still never
    shipped to git from every OTHER box's point of view, and it renders locally
    as an unremarkable `ahead N` — so `git status` cannot surface it and a clean
    tree passed the gate. Live instance: g-306-261 closed with its fix stranded
    on one box for ~15h after a non-fast-forward push rejection (rb-6868).

    Three-dot `@{u}...HEAD` (merge-base), not two-dot: when upstream has moved
    ahead — which is the normal state on a live fleet, and precisely the state
    a rejected push leaves behind — two-dot would also report the PARTNER's
    incoming files as though this box owed them.

    STALENESS IS DELIBERATELY NOT CORRECTED, and the direction is what makes
    that safe. `@{u}` is a local tracking ref, only as fresh as the last fetch
    (rb-4716). A stale ref can only make already-pushed commits look
    undelivered — it OVER-reports, never under-reports, so the error lands on
    the blocking side and is visible. Fetching here instead would put a network
    round-trip in the path of every goal close.

    Fail-open: any git error → []. Notably `@{u}` exits non-zero when the
    branch has no upstream (a fresh local branch, detached HEAD), which is not
    evidence of undelivered work.
    """
    # Tree-identity short-circuit (). A history divergence can be
    # CONTENT-FREE: after a merge whose resolution matched upstream exactly, HEAD
    # and @{u} name different commits while their TREES are byte-identical. The
    # three-dot diff below then reports every file changed since the merge-base --
    # files already present on origin -- so fully-delivered content reads as
    # undelivered and blocks every close. Measured live 2026-08-31 (bravo):
    # a 12-iteration integrate wedge resolved by taking upstream's exact file, after
    # which the resolved blob hashed identically to origin/main.
    #
    # Ordered BEFORE the existing fail-open early-returns per guard-3072: the
    # population this arm exists for is precisely where the old arm has no useful
    # evidence, so evaluating it second would re-create the blind spot it closes.
    # Two-dot (tree-to-tree) is deliberate and is NOT the three-dot below -- the
    # question here is "is the content the same", not "what changed since the
    # merge-base". `--quiet` exits 0 when there is no difference, 1 when there is,
    # and >1 on error; only rc==0 is the identical case. No upstream / detached HEAD
    # exits non-zero and falls through to the existing handling, so the fail-open
    # contract is unchanged.
    try:
        _same = subprocess.run(
            ["git", "-C", str(repo_path), "diff", "--quiet", "@{u}", "HEAD"],
            capture_output=True, text=True, timeout=15,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        _same = None
    if _same is not None and _same.returncode == 0:
        return []

    try:
        result = subprocess.run(
            ["git", "-C", str(repo_path), "diff", "--name-only", "@{u}...HEAD"],
            capture_output=True, text=True, timeout=15,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
        print(f"[uncommitted-gate] git diff vs upstream failed: {exc} — fail-open",
              file=sys.stderr)
        return []
    if result.returncode != 0:
        # No upstream / detached HEAD / not a repo. Not evidence of a problem.
        return []
    undelivered = [p for p in (ln.strip() for ln in result.stdout.splitlines())
                   if p and _is_framework_code(p)]
    return sorted(set(undelivered))


# GitHub account that owns a remote URL: https, ssh://, or scp-style
# (git@github.com:owner/repo), with or without userinfo or a port. No match
# means the host is not GitHub or the shape is unfamiliar -- see _origin_owner.
_GITHUB_OWNER_RE = re.compile(
    r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^/@\s]*@)?github\.com(?::\d+)?[:/]+"
    r"([^/\s]+)/[^/\s]+", re.IGNORECASE)


def _origin_owner(repo: Path) -> Optional[str]:
    """Lower-cased GitHub account that owns `repo`'s `origin`, or None.

    None covers every case where the owner cannot be NAMED: no origin, an
    unreadable config, a non-GitHub host, an unfamiliar URL shape. The caller
    keeps such a repo, so a probe that cannot tell never drops a repo from the
    gate. The URL itself is never returned or printed: it can embed a token.
    """
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "config", "--get", "remote.origin.url"],
            capture_output=True, text=True, errors="replace", timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        return None
    m = _GITHUB_OWNER_RE.match(r.stdout.strip()) if r.returncode == 0 else None
    return m.group(1).lower() if m else None


def _delivery_repo_roots(world_dir: Optional[Path]) -> List[Path]:
    """Repos (beyond the framework repo) whose work must REACH THE DEFAULT
    BRANCH before a goal may close — the cross-repo half of the 2026-05-07
    orphan-code rationale that scope-v1 deliberately deferred.

    The list is DOMAIN STATE, so it lives in the world, not here:
    `<world_dir>/delivery-repos.yaml`, shape `roots: ["/abs/path-or-glob", ...]`
    (globs expand; non-repos and non-dirs are silently dropped). No file, or no
    world_dir, means no cross-repo scanning — the gate stays exactly as
    portable as before for domains that never declare delivery repos.

    OPTIONAL `owners: ["account", ...]` (g-115-6841) narrows the scan to repos
    the fleet delivers. A glob over a checkout directory also matches clones of
    someone else's repo (reference checkouts, forks kept for reading), and
    their unmerged branches are not stranded work this fleet owes, yet each one
    blocked every close. With `owners:` set, a root is dropped only when its
    `origin` is a GitHub URL under a DIFFERENT account (case-insensitive). A
    root whose origin cannot be named (no origin, another host, an unfamiliar
    shape) is KEPT, so an unreadable probe never narrows the gate. Dropped
    roots are named on stderr every run, never silently.

    Parsed with a deliberately narrow hand parser (`roots:` and `owners:` lists
    of quoted scalars) rather than importing yaml: this module is imported by
    daemon endpoints, and a parse failure of an OPTIONAL enrichment file must
    degrade to "feature off", never to an ImportError in the write path.
    """
    if world_dir is None:
        return []
    manifest = world_dir / "delivery-repos.yaml"
    try:
        if not manifest.is_file():
            return []
        raw = manifest.read_text(encoding="utf-8")
    except OSError:
        return []
    entries: List[str] = []
    owners: List[str] = []
    section: Optional[List[str]] = None
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("roots:"):
            section = entries
            continue
        if stripped.startswith("owners:"):
            section = owners
            continue
        if section is not None:
            if stripped.startswith("- "):
                section.append(stripped[2:].strip().strip('"').strip("'"))
            else:
                section = None
    allowed = {o.lower() for o in owners if o}
    roots: List[Path] = []
    foreign: List[str] = []
    import glob as _glob
    for e in entries:
        for hit in sorted(_glob.glob(e)):
            hp = Path(hit)
            if hp.is_dir() and (hp / ".git").exists():
                owner = _origin_owner(hp) if allowed else None
                if owner is not None and owner not in allowed:
                    foreign.append(f"{hp.name} ({owner})")
                    continue
                roots.append(hp)
    if foreign:
        print(f"[uncommitted-gate] NOTE: skipped {len(foreign)} delivery "
              f"repo(s) whose origin owner is not in delivery-repos.yaml "
              f"owners [{', '.join(sorted(allowed))}]: {', '.join(foreign)}",
              file=sys.stderr)
    return roots


def _repo_default_ref(repo: Path) -> Optional[str]:
    """origin's default branch ref, e.g. 'refs/remotes/origin/master'."""
    r = subprocess.run(
        ["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD"],
        capture_output=True, text=True, timeout=10,
    )
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    # No origin/HEAD symref (common on plain clones that never ran
    # `remote set-head`): fall back to whichever conventional default exists.
    for cand in ("refs/remotes/origin/master", "refs/remotes/origin/main"):
        rc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify",
                             "--quiet", cand], capture_output=True, text=True,
                            timeout=10)
        if rc.returncode == 0:
            return cand
    return None


def _repo_landing_ref(repo: Path,
                      world_dir: Optional[Path] = None) -> Optional[str]:
    """The ref correctly-merged work is EXPECTED TO REACH: origin/dev on a
    registry-listed SPLIT repo, else the repo's default branch (g-115-9675).

    WHY THIS IS NOT `_repo_default_ref`. On the registry-listed repos the
    DEFAULT branch (`main`) is the PROD branch and the charter states verbatim
    "Nothing merges to `main` directly" — feature PRs merge to `dev`, and
    dev->main travels only on the weekly promotion PR (asp-370). Asking
    containment against the default branch therefore asks a question whose
    answer is "no" for up to a week BY DESIGN, so every correctly-merged commit
    read as stranded debt and this gate demanded an --override-uncommitted on
    every fresh close in those repos. A commit on `dev` but not `main` is
    PROMOTION BACKLOG owned by asp-370, not debt owned by the goal's author.

    The sibling `completed-not-committed-sweep.py` was fixed for this in
    g-115-9040; this gate was left registry-BLIND (measured: zero references to
    the registry against a 24-hit positive control for `origin` in this file).
    Both now share one registry parse via `_split_repo.split_repo_names`.

    Returns a FULL ref (`refs/remotes/origin/dev`) because that is this module's
    convention and `default_ref` flows on into a `git diff`, a `rev-list`, an
    emitted field and an operator message. The sweep's short-ref spelling is
    deliberately NOT imported — see `_split_repo`'s module docstring.

    Falls back to `_repo_default_ref` whenever the repo is not registry-listed
    OR `refs/remotes/origin/dev` does not exist locally, so a repo listed before
    its dev branch is cut keeps behaving exactly as it does today. Fail-closed:
    an unreadable registry yields the empty set and every repo takes the
    fallback, which is the pre-g-115-9675 behaviour.

    TWO INPUTS ARE EXPLICIT, NOT AMBIENT (g-115-14574, g-115-10710).
    `world_dir` is the world holding the registry; a caller that holds one
    passes it, and only a caller with none falls back to the WORLD_PATH env
    var inside `split_repo_names`. A hand-run without that env var used to read
    an empty registry and land on origin/main. And a LINKED WORKTREE is judged
    by its MAIN checkout's name: its own directory name is arbitrary, so every
    worktree of a split repo read origin/main while the repo read origin/dev."""
    try:
        names = split_repo_names(str(world_dir) if world_dir else None)
        # Structural test, never the name (guard-7498): a linked worktree's
        # `.git` is a FILE. Only such a checkout is resolved through git,
        # because `git -C <dir>` searches ANCESTORS and a plain directory
        # would borrow the enclosing repo's name (guard-5267).
        identity = (_main_checkout(str(repo))
                    if names and (Path(repo) / ".git").is_file() else repo)
        if is_split_repo(identity, names):
            dev = "refs/remotes/origin/dev"
            rc = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
                 dev], capture_output=True, text=True, timeout=10)
            if rc.returncode == 0:
                return dev
    except (subprocess.TimeoutExpired, OSError):
        pass  # fall through to the default branch — never widen on an error
    return _repo_default_ref(repo)


def _refspec_covers_all_heads(repo: Path) -> bool:
    """Can this clone's refs/remotes/* actually SEE every remote branch?

    The local-only test below infers "no remote has this commit" from
    `rev-list --branches --not --remotes`, which walks the LOCAL
    refs/remotes/* cache. That inference is only sound when the fetch
    refspec populates that cache for every branch. On a single-branch
    clone (`remote.origin.fetch = +refs/heads/main:refs/remotes/origin/main`)
    it does not, and NO fetch can repair it -- fetch obeys the same refspec --
    so every commit on every non-default branch reads local-only forever.

    Measured 2026-08-29 (bravo, g-115-3258): Vinheim-Web-App held 3
    local remote-tracking refs against 53 real branches on origin; a commit
    that had been on origin for days blocked EVERY goal close fleet-wide for
    ~3 days. guard-5538.

    This is the same mechanism guard-1250 already measured one namespace over
    -- there the default `+refs/heads/*:refs/remotes/origin/*` refspec does not
    cover refs/workers/*, so that namespace reads as a structural ZERO. Both
    are "the refspec does not reach it, so the local cache is not evidence
    about the remote"; guard-1250 assumes refs/heads IS covered, and this is
    the case where that assumption is false.

    Fail-CLOSED to True (assume coverage) on any git error: a probe failure
    must not silently disable the local-only block that g-115-6784/6785 exist
    to enforce. The unsound direction is only entered on a POSITIVE reading of
    a restricted refspec.
    """
    r = subprocess.run(
        ["git", "-C", str(repo), "config", "--get-all", "remote.origin.fetch"],
        capture_output=True, text=True, timeout=10,
    )
    if r.returncode != 0 or not r.stdout.strip():
        return True
    # A wildcard mapping of refs/heads/* is what populates refs/remotes/* for
    # every branch. Anything narrower (a single explicit branch) does not.
    return any("refs/heads/*" in ln for ln in r.stdout.splitlines())


# Bound on patch walks, and separately on content probes, per repo per run
# (tests 2 and 3 of _landed_by_content share the second). Each costs a few cheap
# git calls; the bound only bites on a pathological branch, and an unprobed
# commit simply keeps blocking -- the safe direction.
_LANDED_PROBE_CAP = 40
# Test 3 reads the ref's own commit patches since the merge-base, restricted to
# the branch's paths: at most this many commits (newest first), and it declines
# a branch touching more paths than fit safely on a command line.
_RANGE_PATCH_COMMIT_CAP = 300
_RANGE_PATCH_PATH_CAP = 100


def _landed_by_content(repo: Path, ref: str,
                       candidates: List[str]) -> Dict[str, str]:
    """Which of `candidates` (commits off `ref`) already have their CONTENT
    on `ref`, merged there under a DIFFERENT sha (g-115-7029).

    WHY. The blocking lane decides "stranded" by SHA REACHABILITY. A squash or
    rebase merge rewrites the sha, so the original commit is unreachable from
    the delivery ref forever while every line of it is there -- and it blocks
    the next innocent close until it ages out of the freshness window. Measured
    repeatedly in the field (guard-6939, guard-6462, the g-115-7029 notes); the
    refused closes were pushed through --override-uncommitted, which teaches
    the override reflex.

    THREE DISCRIMINATORS, in this order (guard-4009 ordering rule 1: a
    single-commit squash satisfies both of the first two, so the patch test must
    run first or its cases are re-bucketed under the content test; the third
    runs last and only on what the first two left, so it cannot move a
    classification they pin):

    1. `patch-equivalent` -- `git log --cherry-mark` finds a commit on `ref`
       with the same patch-id. This is git-native and binary-safe. It catches
       a single-commit squash or a rebase merge even after `ref` has since
       changed the same files. It CANNOT see an N>1 squash: the union patch
       matches none of the N originals (guard-4009).
    2. `content-on-ref` -- every path the branch changed between
       merge-base(ref, X) and X has the SAME content on `ref` as on X, so
       applying the branch to `ref` would be a no-op. That catches an N>1
       squash, and it releases X's off-ref ancestry at once, except the tip of
       another live ref (g-115-10703, see FALSE POSITIVES). It is scoped to
       the branch's own paths because `ref` keeps moving with other work, so a
       whole-tree comparison would never match.
    3. `range-patch-equivalent` -- the patch-id of the branch's COMBINED diff
       (merge-base(ref, X)..X) equals the patch-id of ONE commit on `ref` since
       that merge-base: an N>1 squash, read the way test 1 reads a one-commit
       squash (guard-4009: the combined patch matches none of the N originals,
       but it does match the squash). It survives `ref` changing the same paths
       AFTERWARDS, which test 2 cannot. Git's own cherry walk cannot be aimed at
       a combined range, so both sides go through `git patch-id --stable`,
       limited to the branch's own paths and to _RANGE_PATCH_COMMIT_CAP commits.
       Declined, so the commit keeps blocking, for a branch past
       _RANGE_PATCH_PATH_CAP paths and for a binary change. git 2.43 hashes a
       binary file's blob ids (the `index` line), but that is the git version's
       doing, not patch-id's contract: an id built from the `Binary files ...
       differ` marker alone would equate two different edits of one path. Not
       verified on older gits, so a binary change is declined, not trusted.
       As exact as `git patch-id`: blind to whitespace.

    FALSE POSITIVES. The guarantee is about the probed TIP'S NET STATE: a tip is
    released only when its own net change since the merge-base is on `ref`
    (tests 2 and 3) or its own patch is (test 1), so no WORK its author kept
    can be lost by releasing it. Tests 2 and 3 also release the tip's off-ref
    ANCESTRY, and an ancestor may hold content the tip later undid (a branch
    merged, then reverted): history is all that is lost there, the same trade
    the tree-identity release above already makes. The one ancestor that trade
    does not cover is the TIP OF ANOTHER LIVE REF in the off-default population
    (`refs/heads/*` and `refs/remotes/origin/*`, the refs _check_one_repo draws
    its commits from): its author undid nothing, so the delivered tip's net
    state says nothing about it (g-115-10703). Such a tip is EXCLUDED from the
    ancestry release and is released only by its own probe. Released commits
    are REPORTED, never dropped (guard-1760).

    FALSE NEGATIVES, in the safe direction. A squash that folded review fixups
    into the branch's own files still blocks, since its patch is no longer the
    branch's. So does a squash whose hunks sit within diff-context of other work
    that reached `ref` while the branch was open (the patch-id covers the
    context lines), and anything past _LANDED_PROBE_CAP or a cap above. So does
    a stale branch pointer left inside a released branch's own history (the tip
    of another ref) until its own probe passes.

    TRI-STATE, fail-closed (guard-4009 rule 2): any git error, timeout, missing
    merge-base, empty branch diff or failed patch-id leaves the commit OUT of
    the result, so it keeps blocking. An error never proves a commit landed:
    with the ref tips unreadable, an ancestry release shrinks to the probed
    commit itself.

    Returns {sha: label}, label one of "patch-equivalent", "content-on-ref" or
    "range-patch-equivalent".
    """
    def _git(*args: str) -> Optional[str]:
        try:
            r = subprocess.run(["git", "-C", str(repo), *args],
                               capture_output=True, text=True, timeout=15)
        except (subprocess.TimeoutExpired, OSError):
            return None
        return r.stdout if r.returncode == 0 else None

    def _git_raw(*args: str, feed: Optional[bytes] = None) -> Optional[bytes]:
        # Bytes, not text: a diff is not guaranteed to decode under the locale
        # codec, and a UnicodeDecodeError would escape the fail-closed handling.
        try:
            r = subprocess.run(["git", "-C", str(repo), *args], input=feed,
                               capture_output=True, timeout=15)
        except (subprocess.TimeoutExpired, OSError):
            return None
        return r.stdout if r.returncode == 0 else None

    def _patch_ids(patch: bytes) -> Optional[List[str]]:
        out = _git_raw("patch-id", "--stable", feed=patch)
        if out is None:
            return None
        return [ln.split()[0].decode("ascii", "replace")
                for ln in out.splitlines() if ln.split()]

    wanted = set(candidates)
    landed: Dict[str, str] = {}
    # `%m` prints `=` for a commit patch-equivalent to one on the left (`ref`)
    # side, else `>`. Merges are excluded: they carry no patch of their own and
    # fall to test 2. ONLY `=` may be carried across walks. `>` is relative to
    # THIS walk's left side, which omits every ref commit the tip already
    # contains, so a sibling branch that merged the ref after the squash reads
    # the original as `>`. Measured: 0868ad4 in a product repo, released by its
    # own walk and left blocking by a sibling's, which is why each candidate
    # not yet landed pays for a walk of its own.
    walks = 0
    for sha in candidates:
        if sha in landed:
            continue
        if walks >= _LANDED_PROBE_CAP:
            break
        walks += 1
        out = _git("log", "--cherry-mark", "--right-only", "--no-merges",
                   "--format=%m %H", f"{ref}...{sha}")
        if out is None:
            continue
        for ln in out.splitlines():
            mark, _, c = ln.strip().partition(" ")
            if mark == "=" and c in wanted:
                landed[c] = "patch-equivalent"

    # The tips of the refs the off-default population is drawn from (`--branches
    # --remotes=origin`, in _check_one_repo). Tests 2 and 3 release a tip's whole
    # off-ref ancestry, and that ancestry can hold the tip of a DIFFERENT live
    # branch the delivered one merged and then undid (). Such a tip is
    # released only by its own probe. None (an unreadable listing) releases the
    # probed commit alone and no ancestor: an error never proves a commit landed.
    tips_out = _git("for-each-ref", "--format=%(objectname)",
                    "refs/heads", "refs/remotes/origin")
    ref_tips = None if tips_out is None else set(tips_out.split())

    # Test 3's git output must not depend on this box's config: pinned context,
    # no rename detection, no external or textconv drivers, no colour.
    diff_flags = ("-U3", "--no-renames", "--no-ext-diff", "--no-textconv",
                  "--no-color")
    probes = 0
    for sha in candidates:
        if sha in landed:
            continue
        if probes >= _LANDED_PROBE_CAP:
            break
        probes += 1
        base = _git("merge-base", ref, sha)
        if base is None or not base.strip():
            continue
        changed = _git("diff", "--name-only", "--no-renames",
                       base.strip(), sha, "--")
        differ = _git("diff", "--name-only", "--no-renames", ref, sha, "--")
        if changed is None or differ is None:
            continue
        changed_paths = set(changed.splitlines())
        if not changed_paths:
            continue
        label = None
        if not changed_paths & set(differ.splitlines()):
            label = "content-on-ref"
        elif len(changed_paths) <= _RANGE_PATCH_PATH_CAP:
            # Test 3. The branch's paths moved on after the squash, so test 2
            # cannot match; look for the squash itself in `ref`'s history.
            span = _git_raw("diff", *diff_flags, base.strip(), sha, "--")
            # A binary change is declined (see the docstring).
            binary = span is not None and any(
                ln.startswith((b"Binary files ", b"GIT binary patch"))
                for ln in span.splitlines())
            if span and not binary:
                mine = _patch_ids(span)
                since = _git_raw("log", "-p", "--pretty=medium", "--no-merges",
                                 f"--max-count={_RANGE_PATCH_COMMIT_CAP}",
                                 *diff_flags, f"{base.strip()}..{ref}", "--",
                                 *sorted(changed_paths))
                theirs = _patch_ids(since) if since else None
                if mine and len(mine) == 1 and theirs and mine[0] in theirs:
                    label = "range-patch-equivalent"
        if label is None:
            continue
        covered = _git("rev-list", sha, "--not", ref)
        if covered is None:
            continue
        for c in covered.split():
            if c in wanted and c not in landed and (
                    c == sha or (ref_tips is not None and c not in ref_tips)):
                landed[c] = label
    return landed


# Wall-clock budget for the cross-repo scan inside ONE status write ().
# A close is one HTTP request, and its client gives up at RT_CURL_TIMEOUT (90 s,
# core/scripts/_runtime.sh), but the scan ran serially over every delivery
# checkout with no bound. Measured 2026-11-14 on a loaded 20-cpu box: 20.6 s over
# 78 checkouts (650 git calls, 63% of it in the four per-checkout rev-list
# censuses); the box of the 2026-11-10 incident took 97.8 s and 110.5 s, so the
# client was gone when the daemon wrote its refusal (BrokenPipe) and the caller
# read "WRITE OUTCOME UNKNOWN" instead of the reason. The scan shares its request
# with the lock wait (30 s, mind_api/src/file_locks.py) and the write (about
# 10 s), so 40 s keeps a close that PASSES under the ceiling as well. Past the
# budget the checkouts not yet probed are NAMED in the result (`scan_incomplete`)
# and the close goes on: "a gate that cannot probe must not veto". A caller's
# budget_s=0 means unbounded, for a deliberate full census from the CLI.
SCAN_BUDGET_S = 40.0


def _attribute_dirty_files(repo: Path, dirty_files: List[str],
                           sids: Optional[set], edit_log: Optional[Path],
                           since_ts: Optional[float], slack_s: float = 60.0
                           ) -> tuple[List[str], List[str]]:
    """Split dirty files into (own, peer) using the edit log ().

    Returns (own, peer) where own is the set of files written by sessions in `sids`,
    and peer is the set written by other sessions. When attribution data is missing
    (no sids, no edit log, or no since_ts), returns (dirty_files, []) to preserve
    fail-open behavior — all files block.

    Mirrors worker_unit_dirty() logic: read the edit log for each file's latest
    write since the claim, check if the sid matches the unit's sessions.
    """
    if not sids or not edit_log or since_ts is None:
        return (dirty_files, [])  # fail-open: all files block
    
    cut = since_ts - slack_s
    own: List[str] = []
    peer: List[str] = []
    
    # Build latest-writer map from edit log
    latest: Dict[str, tuple] = {}  # file -> (mtime, sid)
    # Normalize dirty_files to absolute paths for log matching
    wanted_abs = {str(repo / rel) for rel in dirty_files}
    try:
        with open(edit_log, "rb") as fh:
            for raw in fh:
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                f, mt, sid = row.get("file"), row.get("mtime"), row.get("sid")
                if not isinstance(f, str) or isinstance(mt, bool) or not isinstance(mt, (int, float)):
                    continue
                f = f.replace("\\", "/")
                # Match absolute paths from the log against our repo's absolute paths
                if f in wanted_abs and mt >= cut and mt >= latest.get(f, (cut, ""))[0]:
                    latest[f] = (mt, sid.strip() if isinstance(sid, str) else "")
    except OSError:
        return (dirty_files, [])  # fail-open on log error
    
    # Classify each file (map back to relative paths)
    own: List[str] = []
    peer: List[str] = []
    for rel in dirty_files:
        abs_path = str(repo / rel)
        sid = latest.get(abs_path, (cut, ""))[1]
        if sid and sid not in sids:
            peer.append(rel)
        else:
            own.append(rel)
    
    return (own, peer)


def get_stranded_repos(roots: List[Path], fresh_hours: int = 48,
                       goal_id: str = "",
                       world_dir: Optional[Path] = None,
                       budget_s: Optional[float] = None,
                       report: Optional[dict] = None,
                       sids: Optional[set] = None,
                       edit_log: Optional[Path] = None,
                       since_ts: Optional[float] = None) -> List[dict]:
    """The 'built but never connected' probe ( /  class).

    For each delivery repo, two ways work can be DONE-looking without having
    shipped, both measured live twice in one six-hour window before this
    existed:

      dirty_tracked   — modified tracked files sitting in the working tree.
        Untracked files are deliberately ignored here (unlike the framework
        scan): product repos carry build output (.next/, dist/, venvs) whose
        presence is noise, and a NEW product file that matters is always
        accompanied by a tracked-file edit wiring it in. Age-bounded by the
        same `fresh_hours` window as the commits (g-115-12811): a file last
        written before it moves to `stale_dirty_tracked` (visibility without a
        veto), because a checkout left dirty for weeks refused every close on
        its box. A file with no readable mtime (deleted) keeps blocking.

      stranded_commits — the BLOCKING set. Commits younger than `fresh_hours`
        that are off origin's default branch AND are this close's own problem,
        which is two disjoint cases:

          (a) LOCAL-ONLY — reachable from a local branch but contained by NO
              remote ref (`--branches --not --remotes`). Only THIS box can
              deliver them, so they block regardless of which goal made them.
              Congruent with completed-not-committed-sweep's per-sha test
              (`git branch -r --contains <sha>` empty ⇒ local-only), so the
              two agree on one question instead of asking two.

          (b) PUSHED-BUT-UNMERGED AND ATTRIBUTED — on a side branch with a PR
              nobody merged, AND naming `goal_id` in the commit message. This
              is the g-115-6784 / g-115-6785 incident shape, preserved intact:
              a goal that closes with ITS OWN work stranded still refuses.

        Pushed-but-unmerged commits belonging to OTHER goals are reported in
        `unattributed_unmerged` (visibility without a veto). That split is the
        g-115-6851 fix and it exists because the un-attributed predicate had
        NO discriminating power left: measured 2026-08-20 (alpha worker),
        10 of 10 delivery repos blocked, on 26 commits every one of which was a
        teammate's open PR from 4-34h earlier (g-363-09, g-326-422, g-350-194,
        g-335-1305 ...) on a fleet whose normal workflow IS branch+PR. A gate
        that refuses every close fleet-wide is not a gate — it trains an
        override reflex, which is a deleted gate with extra friction
        (guard-2273: when the filtered count equals the population, the
        predicate excluded nothing).

        Age-bounded so one crusty historical branch does not veto every close
        forever; older strandings are reported in `stale_stranded_commits`
        (visibility without a veto).

        NOT the `ahead`-count this goal originally prescribed. Measured the
        same run: `rev-list --count <default_ref>..HEAD` reads 1 on four of the
        ten repos whose HEAD sits on a pushed feature branch, so it would have
        kept false-blocking exactly the repos it was meant to release, while
        also dropping case (b) entirely.

    STALENESS HANDLING is the inverse of get_undelivered_framework_files
    (g-306-261 delivery half): a stale origin/<default> UNDER-delivers (a PR
    merged remotely five minutes ago is not yet in the local ref), which would
    FALSE-BLOCK precisely the most diligent merge-then-close flow. So on a
    would-block hit — and only then — the ref is refreshed with one targeted
    fetch and the repo re-checked. The network round-trip is confined to the
    failing path.

    Fail-open per repo: any git error drops that repo from the result with a
    stderr note. A gate that cannot probe must not veto.

    BOUNDED (g-115-14780). `budget_s` caps the whole scan's wall clock; the scan
    runs on a helper thread so the caller returns AT the budget even while a git
    call is still in flight (each call has its own 15-30 s timeout, so a hung
    checkout alone could otherwise outlast the client). Checkouts are probed in
    `roots` order, one at a time; the ones not finished at the budget are NOT
    probed, which is fail-open like a per-checkout git error, and is counted
    loudly. `report`, when given, is filled with `total`, `probed`, `budget_s`,
    `elapsed_s` and `first_unprobed` (basenames), so the caller can say what the
    verdict covers. `budget_s` None takes SCAN_BUDGET_S, read at call time; 0
    (or less) scans inline, unbounded.

    `world_dir` is the world holding the Split-Repo Registry, handed down to
    `_repo_landing_ref` (g-115-10710); None keeps the WORLD_PATH env fallback.
    """
    t0 = time.monotonic()
    budget_s = SCAN_BUDGET_S if budget_s is None else budget_s
    findings: List[dict] = []
    probed = 0
    if budget_s <= 0:
        for repo in roots:
            finding = _scan_one(repo, fresh_hours, goal_id, world_dir,
                               sids=sids, edit_log=edit_log, since_ts=since_ts)
            probed += 1
            if finding is not None:
                findings.append(finding)
    else:
        lock = threading.Lock()
        stop = threading.Event()
        box: dict = {"findings": [], "probed": 0, "error": None}

        def _worker() -> None:
            try:
                for repo in roots:
                    if stop.is_set():
                        return
                    finding = _scan_one(repo, fresh_hours, goal_id, world_dir,
                                       sids=sids, edit_log=edit_log, since_ts=since_ts)
                    with lock:
                        box["probed"] += 1
                        if finding is not None:
                            box["findings"].append(finding)
            except BaseException as exc:  # noqa: BLE001 — re-raised below, as the inline loop would
                box["error"] = exc

        worker = threading.Thread(target=_worker, name="uncommitted-work-scan",
                                  daemon=True)
        worker.start()
        worker.join(timeout=budget_s)
        stop.set()  # a straggler finishes its current checkout and stops there
        with lock:
            findings = list(box["findings"])
            probed = box["probed"]
            error = box["error"]
        if error is not None:
            raise error
    if report is not None:
        report.update(total=len(roots), probed=probed, budget_s=budget_s,
                      elapsed_s=round(time.monotonic() - t0, 1),
                      first_unprobed=[Path(r).name for r in roots[probed:probed + 5]])
    if probed < len(roots):
        print(f"[uncommitted-gate] WARN: the cross-repo scan stopped at its "
              f"{budget_s:g}s budget after {probed} of {len(roots)} delivery "
              f"checkout(s); the other {len(roots) - probed} were NOT probed "
              f"(fail-open for them), first: "
              f"{', '.join(Path(r).name for r in roots[probed:probed + 5])}",
              file=sys.stderr)
    return findings


def _scan_one(repo: Path, fresh_hours: int, goal_id: str,
              world_dir: Optional[Path],
              sids: Optional[set] = None,
              edit_log: Optional[Path] = None,
              since_ts: Optional[float] = None) -> Optional[dict]:
    """One checkout's finding, or None. The body of the scan loop, moved here
    whole (g-115-14780) and kept in step with it since: the report condition
    carries stale_dirty_tracked (g-115-12811). Fail-open per checkout."""
    try:
        finding = _check_one_repo(repo, fresh_hours, goal_id, world_dir,
                                  sids=sids, edit_log=edit_log, since_ts=since_ts)
        if finding is not None and (finding["dirty_tracked"]
                                    or finding["stranded_commits"]):
            # One retry after a targeted default-branch refresh, so a
            # remotely-merged PR does not read as stranded (see docstring).
            subprocess.run(
                # --prune covers guard-4463: a DELETED remote branch
                # leaves a stale refs/remotes/* ref alive, and an unpruned
                # fetch keeps the orphaned tip readable, so squash-merged
                # work reads as stranded. Refs-only, safe to run anytime.
                ["git", "-C", str(repo), "fetch", "origin",
                 "--quiet", "--no-tags", "--prune"],
                capture_output=True, text=True, timeout=30,
            )
            finding = _check_one_repo(repo, fresh_hours, goal_id, world_dir,
                                      sids=sids, edit_log=edit_log, since_ts=since_ts)
        if finding is not None and (finding["dirty_tracked"]
                                    or finding["stale_dirty_tracked"]
                                    or finding["stranded_commits"]
                                    or finding["stale_stranded_commits"]
                                    or finding["unattributed_unmerged"]
                                    or finding["content_free_stranded_commits"]
                                    or finding["landed_stranded_commits"]):
            return finding
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"[uncommitted-gate] delivery-repo probe failed for "
              f"{repo}: {exc} — fail-open for this repo", file=sys.stderr)
    return None


def _check_one_repo(repo: Path, fresh_hours: int, goal_id: str = "",
                    world_dir: Optional[Path] = None,
                    sids: Optional[set] = None,
                    edit_log: Optional[Path] = None,
                    since_ts: Optional[float] = None) -> Optional[dict]:
    default_ref = _repo_landing_ref(repo, world_dir)
    if default_ref is None:
        print(f"[uncommitted-gate] {repo}: no origin default ref — skipping",
              file=sys.stderr)
        return None

    st = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain",
         "--untracked-files=no"],
        capture_output=True, text=True, timeout=15,
    )
    if st.returncode != 0:
        return None
    dirty = sorted({p for p in (_parse_porcelain_line(l)
                                for l in st.stdout.splitlines()) if p})
    # DIRTY AGE (). The commits below are bounded by `since`; the
    # dirty files had no bound, so one checkout left dirty for weeks refused
    # every close on its box (measured: files dirty 11 and 26 days in checkouts
    # the closing goal never touched; bravo's  close refused on two
    # files staged 12 days earlier). A file last written before the window was
    # not written by this close's work: it is released into stale_dirty_tracked,
    # reported, never dropped. lstat ages a tracked symlink by its own write.
    # No mtime (a deleted path) means the age is unknown, so it keeps blocking:
    # only a measured age releases. A goal holding its claim past the window
    # with its own early edit still dirty is released too; the NOTE names it.
    cutoff = time.time() - fresh_hours * 3600
    stale_dirty: List[str] = []
    for p in dirty:
        try:
            if (repo / p).lstat().st_mtime < cutoff:
                stale_dirty.append(p)
        except OSError:
            pass
    dirty = [p for p in dirty if p not in stale_dirty]

    def _rev_list(args: List[str]) -> List[str]:
        r = subprocess.run(
            ["git", "-C", str(repo), "rev-list", *args],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode != 0:
            return []
        return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]

    # OFF-DEFAULT: reachable from any local or origin ref, not from the default
    # branch. The population both cases below are drawn from.
    off_default = ["--branches", "--remotes=origin", "--not", default_ref]
    # LOCAL-ONLY: contained by no remote ref at all. `--remotes` (no `=origin`)
    # walks refs/remotes/* entirely, matching the sibling sweep's `branch -r`.
    local_only_args = ["--branches", "--not", "--remotes"]
    since = [f"--since={fresh_hours}.hours.ago"]

    fresh_off_default = _rev_list(off_default + since)
    # The local-only inference is only sound when this clone actually fetches
    # every remote branch into refs/remotes/* (guard-5538). When it does not,
    # DROP that half rather than veto on it: the gate's own contract is "a gate
    # that cannot probe must not veto". Attributed commits (this goal's own
    # work, the /6785 shape) still block, and dirty_tracked still
    # blocks -- only the unsound half is dropped.
    refspec_complete = _refspec_covers_all_heads(repo)
    if refspec_complete:
        fresh_local_only = set(_rev_list(local_only_args + since))
    else:
        fresh_local_only = set()
        print(f"[uncommitted-gate] {repo}: remote.origin.fetch does not cover "
              f"refs/heads/* (single-branch clone) -- refs/remotes/* cannot see "
              f"non-default branches, so the local-only test is unsound here and "
              f"is SKIPPED. Delivered work on a side branch would otherwise read "
              f"as stranded forever; no fetch can repair it (guard-5538). "
              f"Verify with `git ls-remote origin`, or widen the refspec to "
              f"`+refs/heads/*:refs/remotes/origin/*`.", file=sys.stderr)
    # Attribution: the fleet's commit convention names the goal as the
    # conventional-commit SCOPE (`fix(): ...`). The needle is the
    # PARENTHESIZED form, byte-identical to completed-not-committed-sweep's
    # `resolve_shas_by_goal_id` (needle = f"({goal_id})"), so the gate and the
    # sweep attribute a commit the same way instead of two ways. A bare
    # substring would also match a prose mention ("supersedes ") and
    # re-introduce a false block — the exact failure being removed here.
    # -F keeps the parens literal rather than a regex group. No goal_id (a
    # bare probe) attributes nothing: the reporting-only direction, never a
    # wider block.
    fresh_attributed = set(
        _rev_list(off_default + since + ["-F", f"--grep=({goal_id})"])
    ) if goal_id else set()

    blocking = [c for c in fresh_off_default
                if c in fresh_local_only or c in fresh_attributed]

    # CONTENT-FREE DIVERGENCE (). This lane reasons purely over the
    # commit GRAPH (`rev-list ... --not default_ref`) and never compares TREES,
    # so a divergence carrying NO content is indistinguishable from genuinely
    # undelivered work. Measured 2026-08-19 during the close of :
    # one delivery repo reported 7 stranded commits, 4 of which were merge
    # commits whose tree was byte-identical to origin/main. The condition is
    # self-perpetuating -- it blocks EVERY subsequent close on that box -- and
    # both ways to clear it are worse than the disease (a destructive local reset
    # the agent cannot perform, or merging a no-op PR into a protected main).
    #
    # SCOPED TO COMMITS REACHABLE FROM HEAD, deliberately. Equal trees at the tip
    # prove only that HEAD's CONTENT is already on the default ref; they say
    # nothing about a side branch, which may carry real undelivered work. The
    # off-default population is drawn from ALL branches and remotes, so releasing
    # it wholesale on a HEAD-only proof would be exactly the mutation this gate
    # exists to prevent. Verified on a fixture carrying both shapes at once:
    # off-default 3, reachable-from-HEAD 2, and the feature commit kept blocking.
    #
    # Released, NEVER dropped: the commits move to `content_free_stranded_commits`
    # and are reported by evaluate(). A diverged local default is still a real
    # thing a maintainer may want to know about -- and equal trees do not prove
    # the intervening commits are worthless (a revert pair has an identical tree).
    # guard-1760: a gate reports what it ran, never only what it declined to look
    # at. Fail-open direction is the SAFE one: any git error leaves content_free
    # empty, so everything keeps blocking and nothing is released by an error.
    content_free: List[str] = []
    if blocking:
        try:
            _same_tree = subprocess.run(
                ["git", "-C", str(repo), "diff", "--quiet", default_ref, "HEAD"],
                capture_output=True, text=True, timeout=15,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            _same_tree = None
        if _same_tree is not None and _same_tree.returncode == 0:
            from_head = set(_rev_list(["HEAD", "--not", default_ref]))
            content_free = [c for c in blocking if c in from_head]
            blocking = [c for c in blocking if c not in from_head]

    # CONTENT LANDED UNDER A NEW SHA (). The release above needs
    # HEAD's whole tree to equal the ref, so it never reaches a squash- or
    # rebase-merged FEATURE-branch commit, the commonest phantom. The
    # discriminators, their order, and their FP/FN behaviour are documented in
    # _landed_by_content. Released commits are reported, never dropped.
    landed: Dict[str, str] = {}
    if blocking:
        landed = _landed_by_content(repo, default_ref, blocking)
        blocking = [c for c in blocking if c not in landed]
    landed_commits = [c for c in fresh_off_default if c in landed]

    unattributed = [c for c in fresh_off_default
                    if c not in set(blocking) and c not in set(content_free)
                    and c not in landed]
    stale = [c for c in _rev_list(off_default) if c not in set(fresh_off_default)]
    
    # WRITER ATTRIBUTION (). Split dirty files into own/peer using the
    # edit log: only files written by the closing unit's sessions should block.
    # When attribution data is missing (no sids, no edit log, or no since_ts),
    # all dirty files block (fail-open, same as before).
    own_dirty, peer_dirty = _attribute_dirty_files(repo, dirty, sids, edit_log, since_ts)
    
    return {
        "repo": str(repo),
        "default_ref": default_ref,
        "dirty_tracked": own_dirty,  # only own files block
        "peer_dirty_tracked": peer_dirty,  # reported, not blocking
        "stale_dirty_tracked": stale_dirty,
        "stranded_commits": blocking[:20],
        "stale_stranded_commits": stale[:20],
        "unattributed_unmerged": unattributed[:20],
        "content_free_stranded_commits": content_free[:20],
        "landed_stranded_commits": landed_commits[:20],
        "landed_via": {c: landed[c] for c in landed_commits[:20]},
        "refspec_complete": refspec_complete,
    }


def _log_override(world_dir: Path, agent_name: str, goal_id: str,
                  justification: str, dirty_files: List[str],
                  halves: Optional[dict] = None,
                  blockers: Optional[List[str]] = None,
                  attribution: Optional[dict] = None) -> None:
    """Append to <world_dir>/uncommitted-work-overrides.jsonl.

    Fail-open: errors print to stderr; the gate never blocks on
    audit-log infrastructure problems.

    `attribution` (g-378-18291) is the worker_unit_dirty() split the close ran
    under — {"own": [...], "peer": [...], "unattributed": [...], ...} — so the
    audit row names which files the gate set aside and why, not just what it
    waived. Absent on rows written before this field existed, and on closes
    that ran no worker attribution: absence means "not recorded", like
    would_block_halves.
    """
    ledger = world_dir / "uncommitted-work-overrides.jsonl"
    record = {
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "agent": agent_name or "unknown",
        "goal_id": goal_id,
        "justification": justification,
        "dirty_files": dirty_files,
    }
    if attribution is not None:
        record["worker_attribution"] = attribution
    #  / guard-5593: record WHICH half the override waived, so a
    # census can count what each half alone would have refused. Absent on rows
    # written before this field existed: absence means "not recorded", not False.
    if halves is not None:
        record["would_block_halves"] = halves
        record["blocking_commits"] = blockers or []
    try:
        locked_append_jsonl(str(ledger), record)
    except Exception as exc:
        print(f"[uncommitted-gate] override-log write failed: {exc}",
              file=sys.stderr)


def evaluate(*, goal_id: str, override: Optional[str], repo_path: Path,
             world_dir: Optional[Path], agent_name: str = "",
             body_role: Optional[str] = None,
             scan_budget_s: Optional[float] = None,
             sids: Optional[set] = None,
             edit_log: Optional[Path] = None,
             since_ts: Optional[float] = None,
             worker_attribution: Optional[dict] = None) -> dict:
    """Run the gate. Pure function for the decision; explicit side effect on override.

    `worker_attribution` (g-378-18291) is the worker_unit_dirty() split a worker
    close ran under ({"own": [...], "peer": [...], "unattributed": [...]}). When
    given, the override audit row names it, so an auditor sees which files the
    gate set aside and why rather than only what it waived. None (the default)
    records nothing — absence means "not recorded", like would_block_halves.

    Args:
        scan_budget_s: wall-clock cap on the cross-repo scan (g-115-14780);
            None takes SCAN_BUDGET_S, 0 is an unbounded census. The result's
            `scan_incomplete` says what a capped scan did not probe.
        goal_id: ID of the goal being closed (audit-log correlation).
        override: justification string, or None for no override. Empty /
            whitespace-only strings are coerced to None with a stderr warn
            — matches the legacy CLI's behavior (an empty audit-log entry
            would defeat the audit's purpose).
        repo_path: Path to scan with `git status --porcelain`. Usually
            the framework repo.
        world_dir: WORLD_DIR for the override audit log. None disables
            the audit-log write (with a stderr warning).
        agent_name: MIND_AGENT value for the audit-log "agent" field.
            Empty string is recorded as "unknown" to match legacy.

    Returns:
        Dict with keys would_block, dirty_framework_files, repo_path,
        goal_id, override_applied. Byte-for-byte JSON-equivalent to the
        legacy CLI's payload.
    """
    # Empty/whitespace-only override → treat as no override + warn. This
    # mirrors the legacy CLI's `main()` block at L226-235; the rationale
    # there is that an empty-justification audit entry would defeat the
    # audit's purpose, and exiting non-zero would silently fail-open in
    # the subprocess caller (which fail-opens on non-JSON exits).
    effective_override = override
    if effective_override is not None and effective_override.strip() == "":
        print("[uncommitted-gate] WARN: --override is empty/whitespace-only "
              "— treating as no override. Provide a real justification or "
              "commit the dirty files.", file=sys.stderr)
        effective_override = None

    dirty = get_dirty_framework_files(repo_path)

    # DELIVERY half (). Enforced ONLY for the role contractually
    # responsible for pushing. A worker Body commits locally and deliberately
    # does NOT push — that is the  contract, not an oversight — so
    # blocking a worker here would refuse every legitimate worker close in the
    # fleet. Its undelivered files are still REPORTED, because the reducer that
    # consumes its carrier ref needs to know what is outstanding.
    #
    # An UNKNOWN role does not block either. BODY_ROLE is injected by the
    # PreToolUse bash hook, so it is reliably present on the CLI path and may be
    # absent on the daemon path; treating "absent" as "reducer" would make the
    # gate's behaviour depend on which of the two call paths a caller happened
    # to take. A false block stalls the loop for everyone, while the failure
    # this gate catches is already visible in the payload — so unknown reports
    # and warns rather than refusing.
    undelivered = get_undelivered_framework_files(repo_path)
    role = (body_role or "").strip().lower() or None
    delivery_blocks = bool(undelivered) and role == "reducer"
    if undelivered and role != "reducer":
        print(f"[uncommitted-gate] NOTE: {len(undelivered)} framework file(s) "
              f"committed but NOT pushed to upstream (body_role="
              f"{role or 'unknown'}; not blocking): {', '.join(undelivered[:5])}"
              + (" ..." if len(undelivered) > 5 else ""), file=sys.stderr)

    # CROSS-REPO delivery half ( / : two goals in one
    # six-hour window closed 'completed' with their product-repo commits
    # stranded on unmerged branches — built, reported done, never connected).
    # Scanned only when the domain declares delivery repos; blocks REGARDLESS
    # of body role: the worker commit-not-push contract () covers the
    # framework repo's carrier-ref flow, while product repos are push+PR+merge
    # for every role. Overridable like everything else here — a goal that
    # legitimately closes with a PR still open passes
    # --override-uncommitted "PR #N open", which puts the pointer on the audit
    # ledger instead of leaving the stranding silent.
    scan: dict = {}
    stranded = get_stranded_repos(_delivery_repo_roots(world_dir),
                                  goal_id=goal_id or "", world_dir=world_dir,
                                  budget_s=scan_budget_s, report=scan,
                                  sids=sids, edit_log=edit_log, since_ts=since_ts)
    stranded_blocks = any(f["dirty_tracked"] or f["stranded_commits"]
                          for f in stranded)
    for f in stranded:
        if f["stale_stranded_commits"] and not (f["dirty_tracked"]
                                                or f["stranded_commits"]):
            print(f"[uncommitted-gate] NOTE: {f['repo']} carries "
                  f"{len(f['stale_stranded_commits'])} stranded commit(s) "
                  f"older than the freshness window (reporting, not blocking)",
                  file=sys.stderr)
        # . Released by age, and reported every run for the same
        # reason as the releases below: a veto that stops firing silently is
        # indistinguishable from a gate someone deleted.
        if f["stale_dirty_tracked"]:
            old = f["stale_dirty_tracked"]
            print(f"[uncommitted-gate] NOTE: {f['repo']} carries {len(old)} "
                  f"modified tracked file(s) last written before the freshness "
                  f"window, so not this close's work (reporting, not blocking): "
                  f"{', '.join(old[:5])}" + (" ..." if len(old) > 5 else ""),
                  file=sys.stderr)
        # Released by the  attribution split. Reported every run so
        # the release is VISIBLE: a stranding that stops blocking silently is
        # indistinguishable from a gate someone deleted.
        if f["unattributed_unmerged"]:
            print(f"[uncommitted-gate] NOTE: {f['repo']} carries "
                  f"{len(f['unattributed_unmerged'])} fresh commit(s) pushed to "
                  f"an unmerged branch by OTHER goals (not {goal_id or 'this goal'}"
                  f") — reporting, not blocking", file=sys.stderr)
        # . Released by the tree-identity split, and reported every run
        # for the same reason as the two above: a stranding that stops blocking
        # SILENTLY is indistinguishable from a gate someone deleted (guard-1760).
        # A diverged local default is still worth a maintainer's attention even
        # though it owes no content.
        if f["content_free_stranded_commits"]:
            print(f"[uncommitted-gate] NOTE: {f['repo']} carries "
                  f"{len(f['content_free_stranded_commits'])} commit(s) diverging "
                  f"from {f['default_ref']} whose HEAD TREE is byte-identical to "
                  f"it — no undelivered content, so reporting, not blocking. "
                  f"History divergence only (e.g. merges resolved to upstream's "
                  f"exact bytes); clear it with a fast-forward or leave it.",
                  file=sys.stderr)
        # . Released by content, and reported every run for the same
        # reason: a stranding that stops blocking must never do so silently.
        if f["landed_stranded_commits"]:
            via = sorted(set(f["landed_via"].values()))
            print(f"[uncommitted-gate] NOTE: {f['repo']} carries "
                  f"{len(f['landed_stranded_commits'])} commit(s) off "
                  f"{f['default_ref']} whose CONTENT is already on it "
                  f"({', '.join(via)}) -- squash- or rebase-merged under a new "
                  f"sha, so reporting, not blocking.", file=sys.stderr)

    would_block = (bool(dirty) or delivery_blocks or stranded_blocks) \
        and effective_override is None

    if effective_override is not None and (dirty or undelivered or stranded):
        if world_dir is None:
            print("[uncommitted-gate] WARN: no WORLD_DIR — skipping override log",
                  file=sys.stderr)
        else:
            _log_override(
                world_dir, agent_name, goal_id, effective_override,
                sorted(set(dirty) | set(undelivered)),
                halves={"dirty": bool(dirty), "delivery": delivery_blocks,
                        "stranded": stranded_blocks},
                blockers=sorted(
                    f"{f['repo']}:{c if isinstance(c, str) else c.get('sha', c)}"
                    for f in stranded for c in f["stranded_commits"])[:40],
                # : name the worker attribution the close ran under,
                # so the audit row says which files were set aside as peer or
                # unattributed, not only what was waived.
                attribution=worker_attribution)

    # The three pre-existing keys keep their exact names and semantics — the
    # daemon endpoints and aspirations.py read them positionally by name, and
    # `dirty_framework_files` must NOT start carrying undelivered paths (they
    # are a different failure with a different remedy: push, not commit).
    return {
        "would_block": would_block,
        "dirty_framework_files": dirty,
        "repo_path": str(repo_path),
        "goal_id": goal_id,
        "override_applied": effective_override,
        "undelivered_framework_files": undelivered,
        "delivery_would_block": delivery_blocks,
        "body_role": role,
        "stranded_repos": stranded,
        "stranded_would_block": stranded_blocks,
        # : None when the whole cross-repo census ran; else what the
        # budget cut off, so a verdict never reads as covering checkouts it did
        # not probe (guard-1760: report what the gate ran, never only what it
        # declined to look at).
        "scan_incomplete": (scan if scan.get("probed", 0) < scan.get("total", 0)
                            else None),
    }


# ---------------------------------------------------------------------------
# The refusal a caller READS ()
# ---------------------------------------------------------------------------
# evaluate() returns the whole census, and the daemon used to hand all of it
# back as the refusal. Measured 2026-09-23 on a worker Body: 55,900 bytes around
# ONE blocking commit, listed 12 times (its repo plus 11 worktrees sharing the
# object store) among 629 non-blocking stale SHAs, with no remedy line. The Body
# read that wall as grounds to override. So the refusal leads with a verdict,
# lists each blocking item ONCE with the remedy for its kind, and reduces what
# did not block to counts. Nothing that DECIDES is cut (guard-3416), and the
# full census stays one command away.

def describe_commit(repo: str, sha: str) -> dict:
    """Subject, and the remote and local branches holding one commit.
    Fail-soft: a git error leaves a field empty and never raises."""
    info: dict = {"subject": "", "remote_branches": [], "local_branches": []}
    for key, args in (("subject", ["log", "-1", "--format=%s", sha]),
                      ("remote_branches", ["branch", "-r", "--contains", sha]),
                      ("local_branches", ["branch", "--contains", sha])):
        try:
            # UTF-8 explicitly: a subject is free text, and the locale codec
            # (cp1252 on a Windows daemon outside UTF-8 mode) raised on U+201D.
            r = subprocess.run(["git", "-C", repo, *args],
                               capture_output=True, text=True, timeout=10,
                               encoding="utf-8", errors="replace")
        except (subprocess.TimeoutExpired, OSError):
            continue
        if r.returncode != 0:
            continue
        if key == "subject":
            info[key] = r.stdout.strip()[:100]
        else:
            # `branch` marks the current branch `*` and one checked out in
            # another worktree `+`; `origin/HEAD -> origin/main` is an alias.
            info[key] = sorted({ln.strip().lstrip("*+ ")
                                for ln in r.stdout.splitlines()
                                if ln.strip() and "->" not in ln})[:3]
    return info


def _main_checkout(repo: str) -> str:
    """The checkout owning `repo`'s objects: `repo` itself unless it is a
    linked worktree. Fail-soft to `repo`."""
    try:
        r = subprocess.run(["git", "-C", repo, "rev-parse",
                            "--path-format=absolute", "--git-common-dir"],
                           capture_output=True, text=True, timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        return repo
    common = Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    return str(common.parent) if common is not None and common.name == ".git" else repo


def refusal_body(goal_id: str, result: dict, describe=describe_commit,
                 main_checkout=_main_checkout) -> dict:
    """The 400 body for a blocked close. It builds and never decides: call it
    only after evaluate() returned would_block. A failure in here must never
    become an approval (guard-3803), so the endpoint falls back to the raw
    payload on any exception."""
    repos = result.get("stranded_repos") or []
    dirty = result.get("dirty_framework_files") or []
    delivery_blocks = bool(result.get("delivery_would_block"))
    undelivered = result.get("undelivered_framework_files") or []

    holders: Dict[str, List[dict]] = {}
    for f in repos:
        for sha in f.get("stranded_commits") or []:
            holders.setdefault(sha, []).append(f)
    commits = []
    for sha, fs in holders.items():
        info = describe(fs[0]["repo"], sha)
        remote = info.get("remote_branches") or []
        commits.append({
            "sha": sha[:10],
            "repo": main_checkout(fs[0]["repo"]),
            "checkouts_holding_it": len(fs),
            "subject": info.get("subject") or "",
            "branch": (remote or info.get("local_branches") or ["?"])[0],
            "pushed": bool(remote),
            "must_reach": fs[0].get("default_ref") or "the default branch",
        })
    tracked = {f["repo"]: f["dirty_tracked"] for f in repos if f.get("dirty_tracked")}
    local = [c for c in commits if not c["pushed"]]
    pushed = [c for c in commits if c["pushed"]]

    def _refs(cs):
        return ", ".join(sorted({c["must_reach"] for c in cs}))

    # One line per blocking KIND, and an override is offered only where the
    # gate's design says it is legitimate (guard-5593): another goal's dirty
    # files, or a PR deliberately left open. A local-only commit has no PR that
    # could be open, so it gets no override line.
    blocking: dict = {}
    kinds, remedy = [], []
    if dirty:
        blocking["dirty_framework_files"] = dirty
        kinds.append(f"{len(dirty)} uncommitted framework file(s)")
        remedy.append("Commit the uncommitted framework files if they are this "
                      "goal's work, then retry. If another goal or a partner owns "
                      "them, retry with --override-uncommitted \"<whose they are>\" "
                      "(audited).")
    if delivery_blocks and undelivered:
        blocking["undelivered_framework_files"] = undelivered
        kinds.append(f"{len(undelivered)} committed but unpushed framework file(s)")
        remedy.append("Push the committed framework files, then retry.")
    if commits:
        blocking["commits"] = commits
        kinds.append(f"{len(commits)} commit(s) not on the branch they must reach")
    if local:
        remedy.append(f"Push the branch holding each LOCAL-only commit, open its PR "
                      f"into {_refs(local)}, merge it, then retry.")
    if pushed:
        remedy.append(f"Merge the PR of each pushed commit's branch into "
                      f"{_refs(pushed)}, then retry. A branch with no PR needs one "
                      "opened first. Only if the PR is meant to stay open: retry "
                      "with --override-uncommitted \"PR #<n> open\" (audited).")
    if tracked:
        blocking["dirty_tracked"] = tracked
        kinds.append(f"modified tracked files in {len(tracked)} checkout(s)")
        remedy.append("Commit and deliver the modified tracked files, or revert "
                      "them, then retry.")
    if dirty or pushed:
        remedy.append("An override needs a justification VALUE: a bare "
                      "--override-uncommitted is ignored and the close stays refused.")

    not_blocking: dict = {}
    for k in ("stale_dirty_tracked", "stale_stranded_commits", "unattributed_unmerged",
              "content_free_stranded_commits", "landed_stranded_commits"):
        n = sum(len(f.get(k) or []) for f in repos)
        if n:
            not_blocking[k] = n
    if undelivered and not delivery_blocks:
        not_blocking["unpushed_framework_files"] = len(undelivered)
    if repos:
        not_blocking["checkouts_with_findings"] = len(repos)
    omit = {"stranded_repos"} | ({"undelivered_framework_files"}
                                 if not delivery_blocks else set())
    # : a capped scan must not read as the whole census. The verdict
    # is the first thing a caller reads, so the caveat goes there.
    scan = result.get("scan_incomplete")
    partial = (f" The cross-repo scan stopped at its {scan.get('budget_s', '?')}s "
               f"budget after {scan.get('probed', '?')} of {scan.get('total', '?')} "
               "checkouts, so more blockers may sit in the rest." if scan else "")
    return {
        "error": "uncommitted_work_blocked",
        "gate": "uncommitted-work-gate",
        "verdict": (f"REFUSED: {goal_id} status was NOT changed. Blocking: "
                    f"{'; '.join(kinds) or 'see gate_output'}. Each is listed "
                    "once under `blocking`; `remedy` says what clears it."
                    + partial),
        "blocking": blocking,
        "remedy": remedy,
        "not_blocking": not_blocking,
        "full_output": ("python3 core/scripts/uncommitted-work-gate.py "
                        f"--goal-id {goal_id} --scan-budget-s 0"),
        "gate_output": {k: v for k, v in result.items() if k not in omit},
    }
