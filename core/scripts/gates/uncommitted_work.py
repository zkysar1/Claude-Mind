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
from typing import Any, Dict, Iterable, List, Optional

# _fileops lives at core/scripts/_fileops.py — our parent dir. The CLI
# wrapper has sys.path set up to find it; daemon callers do too via
# `mind_api/src/file_locks.py`'s sys.path insertion.
from _fileops import locked_append_jsonl  # type: ignore
from _path_roots import norm_path  # type: ignore
# Split-Repo Registry: ONE parse, shared with completed-not-committed-sweep.py
# (). Same sys.path story as _fileops above — both live in our parent.
from _spawn_failures import note_child_exit  # type: ignore
from _split_repo import is_split_repo, split_repo_names  # type: ignore
from goal_id_patterns import GOAL_ID_ANCHORED_WIDE  # type: ignore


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
    # The daemon's source (): one of the five files of the  fix
    # that was never committed, and no check counted it.
    re.compile(r"^mind_api/(src|tests|scripts)/.+\.py$"),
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
    (this unit's ledger first, then the co-resident ones) names another session is a `peer`, with
    or without a goal_id; and a newest row that is a Bash-recorder row — an empty goal_id with no
    sid, or a `candidates` key the recorder writes when several in-flight windows credit the same
    mtime — never proves the unit wrote the file, so it is set aside as `unattributed` even when
    its sid names the unit. A row that names the unit's session keeps the old `own` reading, with
    or without a goal_id: the Write/Edit recorder stamps no goal for a session that holds no claim
    (g-378-18813), so an empty goal_id alone never marks a Bash row.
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
                        # candidates key, and its goal_id is empty whenever the
                        # editing session holds no claim (; empty on
                        # most rows before that, ) — so an empty
                        # goal_id alone does NOT identify a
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


def files_named_in(text: Optional[str], files: Iterable[str]) -> set:
    """Which of files an override's text names: by repo path, by its last two path
    parts, or by file name when no other listed file shares it.

    An override waives what it names and nothing else (g-306-718). Measured 2026-12-15:
    a worker close named two leftovers of earlier units, and the waiver also passed the
    three files holding its own fix, which were never committed."""
    files = list(files)
    t = (text or "").replace("\\", "/").lower()
    bases = [f.rsplit("/", 1)[-1].lower() for f in files]
    out = set()
    for f, base in zip(files, bases):
        path = f.lower()
        forms = [(r"(?<![\w.-])", path), (r"(?<![\w./-])", "/".join(path.split("/")[-2:]))]
        if bases.count(base) == 1:
            forms.append((r"(?<![\w./-])", base))
        if any(re.search(before + re.escape(form) + r"(?![\w-]|\.\w)", t)
               for before, form in forms):
            out.add(f)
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


# Landing-ref commits read per squash-listing probe, newest first ().
# The matching squash is the newest commit that lists the subject, so the cap only
# bites on a subject reused many times, and an unread hit leaves the commit armed.
_SQUASH_LIST_MATCH_CAP = 20


def _listed_in_landed_squash(repo: Path, ref: str,
                             candidates: List[str]) -> Dict[str, str]:
    """Which of `candidates` (own-attributed commits off `ref`) are LISTED by
    subject in the message of a commit that landed on `ref` after them
    (g-115-10704).

    WHY. _landed_by_content releases a commit only when a patch test passes on a
    commit it probes, and it probes only its candidates. A commit from the middle
    of a squash-merged branch passes none of them (its range is a prefix of the
    squash's patch), and the branch's tip releases it only when the tip is a
    candidate too. Measured over the 31 h to 2026-12-09 (world audit-reports/
    g-115-10704/census-20261209): one of nine armed rows was a commit
    squash-merged under a new sha 19.6 h before the close it refused. The
    hosting service's squash message names every commit of the branch by subject
    (`* <subject>`) and a one-commit squash carries it as its title
    (`<subject> (#N)`), so the squash names the commit without a sha.

    THREE CONDITIONS, all required, each against a different false release:
    1. a LINE of a `ref` commit's message is the subject: the whole line,
       optionally after a `* ` or `- ` bullet and before a ` (#N)` suffix. Not a
       substring: a longer subject, a quoted `Revert "<subject>"` title and a
       prose mention would all pass one.
    2. that commit's committer time is not before the candidate's. A squash lands
       after the commits it squashes, so an older commit reusing the subject
       (a recurring goal's cycles repeat theirs) cannot release it.
    3. every path the candidate changed is among the paths that commit changed. A
       later unrelated commit reusing the subject (1 and 2 hold) would have to
       rewrite the same files as well.

    FALSE NEGATIVES, in the safe direction (the commit stays armed): a service
    that squashes with the pull-request title alone lists no subjects; a path the
    squash netted out (changed, then restored inside the branch); a subject that
    spans two lines; a merge, a root or an empty commit on either side (diff-tree
    lists no paths for it); a squash past _SQUASH_LIST_MATCH_CAP hits; a candidate
    past _LANDED_PROBE_CAP.

    FALSE POSITIVES. A release needs a `ref` commit that lists the identical
    subject, lands later and rewrites every path the candidate rewrote. One whose
    work did not stay is a squash that was later reverted: the squash still lists
    the subject (the revert's own `Revert "..."` title is refused by 1). The
    same trade _landed_by_content makes for a branch merged and then reverted.

    TRI-STATE, fail-closed: a git error or timeout, or an unreadable subject,
    time or path set, leaves the commit OUT of the result. An error never
    releases a commit.

    Returns {candidate sha: the `ref` commit that lists it}. A released commit is
    REPORTED, never dropped (guard-1760).
    """
    def _git(*args: str) -> Optional[str]:
        # UTF-8 explicitly: a subject is free text (see describe_commit).
        try:
            r = subprocess.run(["git", "-C", str(repo), *args],
                               capture_output=True, text=True, timeout=15,
                               encoding="utf-8", errors="replace")
        except (subprocess.TimeoutExpired, OSError):
            return None
        return r.stdout if r.returncode == 0 else None

    def _paths(sha: str) -> Optional[set]:
        out = _git("diff-tree", "--no-commit-id", "--name-only", "-r", "-z",
                   "--no-renames", sha)
        return None if out is None else {p for p in out.split("\0") if p}

    listed: Dict[str, str] = {}
    for probes, sha in enumerate(candidates):
        if probes >= _LANDED_PROBE_CAP:
            break
        meta = _git("log", "-1", "--format=%ct%x00%s", sha)
        if meta is None:
            continue
        when, _, subject = meta.rstrip("\n").partition("\0")
        subject = subject.strip()
        mine = _paths(sha)
        if not when.isdigit() or not subject or not mine:
            continue
        line = re.compile(r"^(?:[*-]\s+)?" + re.escape(subject)
                          + r"(?:\s+\(#\d+\))?$")
        hits = _git("log", ref, f"--max-count={_SQUASH_LIST_MATCH_CAP}", "-F",
                    f"--grep={subject}", "--format=%H%x1f%ct%x1f%B%x1e", "--")
        if hits is None:
            continue
        for rec in hits.split("\x1e"):
            parts = rec.strip("\n").split("\x1f", 2)
            if len(parts) != 3 or not parts[1].isdigit():
                continue
            lander, landed_at, message = parts
            if int(landed_at) < int(when):
                continue
            if not any(line.match(ln.rstrip()) for ln in message.splitlines()):
                continue
            theirs = _paths(lander)
            if theirs is not None and mine <= theirs:
                listed[sha] = lander
                break
    return listed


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
    # Absolute paths in the one spelling both sides are compared in. A Windows host spells a
    # file C:\x, C:/x or /c/x, and the recorder writes the last (uncommitted-edits-record.sh).
    wanted_abs = {norm_path(str(repo / rel)) for rel in dirty_files}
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
                f = norm_path(f)
                # Match absolute paths from the log against our repo's absolute paths
                if f in wanted_abs and mt >= cut and mt >= latest.get(f, (cut, ""))[0]:
                    latest[f] = (mt, sid.strip() if isinstance(sid, str) else "")
    except OSError:
        return (dirty_files, [])  # fail-open on log error
    
    # Classify each file (map back to relative paths)
    own: List[str] = []
    peer: List[str] = []
    for rel in dirty_files:
        sid = latest.get(norm_path(str(repo / rel)), (cut, ""))[1]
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
                       since_ts: Optional[float] = None,
                       left_here: Optional[Dict[str, str]] = None) -> List[dict]:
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
        (visibility without a veto). A commit naming `goal_id` has no age bound
        (g-306-718): it can only be this goal's own.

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
                               sids=sids, edit_log=edit_log, since_ts=since_ts, left_here=left_here)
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
                                       sids=sids, edit_log=edit_log, since_ts=since_ts,
                                       left_here=left_here)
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
              since_ts: Optional[float] = None,
              left_here: Optional[Dict[str, str]] = None) -> Optional[dict]:
    """One checkout's finding, or None. The body of the scan loop, moved here
    whole (g-115-14780) and kept in step with it since: the report condition
    carries stale_dirty_tracked (g-115-12811). Fail-open per checkout."""
    try:
        finding = _check_one_repo(repo, fresh_hours, goal_id, world_dir, sids=sids,
                                  edit_log=edit_log, since_ts=since_ts, left_here=left_here)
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
            finding = _check_one_repo(repo, fresh_hours, goal_id, world_dir, sids=sids,
                                      edit_log=edit_log, since_ts=since_ts, left_here=left_here)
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


def _named_in_subject(repo: Path, shas: List[str], goal_id: str) -> List[str]:
    """Those of `shas` whose SUBJECT line holds "(goal_id)" ().

    `git log --grep` reads the whole message, and a squash lists the subjects of the commits
    it carried in its body. The weekly promotion commit of a split repo names hundreds of
    goals that way, sits on the production branch and never reaches the landing ref, so it
    read as every one of those goals' own unlanded commit (one close in three weeks while the
    age bound still hid the older ones). A commit that carried the work is not the work. A
    commit git cannot describe is dropped: a repository that cannot be read never refuses a
    close."""
    kept: List[str] = []
    needle = f"({goal_id})"
    for i in range(0, len(shas), 200):
        chunk = shas[i:i + 200]
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), "show", "-s", "--format=%H%x1f%s", *chunk],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        except (subprocess.TimeoutExpired, OSError):
            continue
        if r.returncode != 0:
            continue
        named = {ln.split("\x1f", 1)[0] for ln in r.stdout.splitlines()
                 if "\x1f" in ln and needle in ln.split("\x1f", 1)[1]}
        kept += [s for s in chunk if s in named]
    return kept


def _check_one_repo(repo: Path, fresh_hours: int, goal_id: str = "",
                    world_dir: Optional[Path] = None,
                    sids: Optional[set] = None,
                    edit_log: Optional[Path] = None,
                    since_ts: Optional[float] = None,
                    left_here: Optional[Dict[str, str]] = None) -> Optional[dict]:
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
    # NO AGE BOUND (). The window keeps other goals' old branches out of this
    # close; a commit that names this goal is this goal's own however old it is. Of 124
    # goals called done before their pull request merged (2026-11-01 to 12-15), 14 had a
    # pull request already older than the window, so the gate passed them unseen.
    own = _rev_list(off_default + ["-F", f"--grep=({goal_id})"]) if goal_id else []
    # --grep read the whole message; the goal's own commit names it in its SUBJECT. The sweep
    # named above still reads the whole message.
    own = _named_in_subject(repo, own, goal_id)
    # What an earlier close left to this goal is its own too, whatever the message says.
    # rc 1 is "not on the ref"; a commit this checkout does not hold is another repo's.
    for sha in left_here or {}:
        if sha not in own and subprocess.run(
                ["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, default_ref],
                capture_output=True, timeout=15).returncode == 1:
            own.append(sha)
    own_set = set(own)

    # This goal's own first, so the report caps below never cut them.
    blocking = own + [c for c in fresh_off_default
                      if c in fresh_local_only and c not in own_set]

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
    # What the patch tests leave of this goal's own commits is then read against the
    # squash messages (, _listed_in_landed_squash).
    landed: Dict[str, str] = {}
    if blocking:
        landed = _landed_by_content(repo, default_ref, blocking)
        left = [c for c in blocking if c in own_set and c not in landed]
        if left:
            landed.update((c, f"listed by {lander[:10]}") for c, lander in
                          _listed_in_landed_squash(repo, default_ref, left).items())
    landed_commits = [c for c in blocking if c in landed]
    blocking = [c for c in blocking if c not in landed]

    unattributed = [c for c in fresh_off_default
                    if c not in set(blocking) and c not in set(content_free)
                    and c not in landed]
    seen = own_set | set(fresh_off_default)
    stale = [c for c in _rev_list(off_default) if c not in seen]
    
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
        # The part of `stranded_commits` THIS goal has to land (its message names the goal,
        # or an earlier close left it here), which no override text waives unless it says
        # who lands it (see evaluate).
        "stranded_attributed_commits": [c for c in blocking if c in own_set][:20],
        "stale_stranded_commits": stale[:20],
        "unattributed_unmerged": unattributed[:20],
        "content_free_stranded_commits": content_free[:20],
        "landed_stranded_commits": landed_commits[:20],
        "landed_via": {c: landed[c] for c in landed_commits[:20]},
        "refspec_complete": refspec_complete,
    }


# ---------------------------------------------------------------------------
# The override evidence check ()
# ---------------------------------------------------------------------------
# Incident: a worker Body wrote two SKILL.md files, then closed 72 goals with
# --override-uncommitted saying they "belong to another session" — one of them
# that Body's own earlier unit ("this unit changed no files", which was false).
# The gate refused each close and the free-text reason waived every refusal.
# The mtime evidence alone falsified the FIRST waiver: the files changed on
# 2026-12-13 and the Body started on 2026-12-11. So an override whose reason
# attributes a dirty path to another session, or says the unit changed no
# files, is tested against the evidence the gate can read: the path's mtime
# against the closing Body's started_at (sessions/<sid>/body-manifest.yaml)
# and the edit records naming the path. Fail-open: no Body start or no
# evidence at all checks nothing and waives as before.

# : broadened to catch attribution claims in natural language beyond
# the original narrow patterns. Foreign-attribution: the reason says another
# session/agent/writer owns the dirty files. Self-denial: the reason says this
# unit changed nothing / made no edits / is read-only.
_OVERRIDE_PEER_RE = re.compile(
    r"another\s+session|another\s+agent|other\s+session|other\s+agent"
    r"|another\s+body|peer\s+session|not\s+this\s+(unit|body|session)"
    # --- broadened () ---
    r"|parallel\s+session|sibling\s+agent|the\s+other\s+worker"
    r"|different\s+session|concurrent\s+session|other\s+worktree"
    r"|someone\s+else\s+edited|external\s+change"
    r"|was\s+modified\s+by|already\s+handled|taken\s+care\s+of\s+elsewhere"
    r"|pre-existing\s+dirty|was\s+already\s+modified"
    r"|not\s+mine|not\s+this\s+unit|written\s+by\s+another",
    re.IGNORECASE)
_OVERRIDE_NO_CHANGES_RE = re.compile(
    r"changed?\s+no\s+files?|no\s+files?\s+(were|was)\s+changed?|changed?\s+nothing"
    # --- broadened () ---
    r"|didn't\s+touch|did\s+not\s+touch|made\s+no\s+edits"
    r"|read-only|no\s+edits\s+were\s+made|made\s+no\s+changes"
    r"|didn't\s+write|did\s+not\s+write|no\s+writes?\s+(were|was)\s+(made|done)",
    re.IGNORECASE)


def _body_started_at(agent_name: str, sid: str, repo_path: Path) -> Optional[float]:
    """The closing Body's started_at as an epoch, or None when unreadable.

    Tries the per-session manifest first (sessions/<sid>/body-manifest.yaml);
    falls back to a `started_at` line in the agent-level manifest when the
    session dir carries none (older layouts). A naive timestamp is read as UTC,
    matching the fleet's TZ posture. Fail-open: anything unreadable is None.
    """
    if not agent_name or not sid:
        return None
    repo_root = Path(repo_path).resolve()
    candidates = [repo_root / "agents" / agent_name / "sessions" / sid / "body-manifest.yaml",
                  repo_root / "agents" / agent_name / "body-manifest.yaml"]
    for man in candidates:
        try:
            text = man.read_text(encoding="utf-8")
        except OSError:
            continue
        m = re.search(r"^started_at:\s*['\"]?([^'\"\n]+)", text, re.MULTILINE)
        if not m:
            continue
        raw = m.group(1).strip()
        try:
            parsed = dt.datetime.fromisoformat(raw)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    return None


def _ledger_naming(agent_name: str, repo_path: Path, files: List[str]) -> Dict[str, dict]:
    """{rel_path: newest edit row naming it} across ALL agents' edit logs on this box.

    Reads the closing agent's agent-level ledger (session/uncommitted-edits.jsonl)
    and its per-session ledgers, then every OTHER agent's agent-level ledger
    (g-378-19131, following the worker_unit_dirty co-resident pattern at L137).
    A row "names" a path when its `file` matches the repo-relative path
    (normalised). Newest wins on mtime. Fail-open: unreadable logs contribute
    nothing.
    """
    out: Dict[str, dict] = {}
    if not agent_name:
        return out
    repo_root = Path(repo_path).resolve()
    wanted = {f.replace("\\", "/") for f in files}
    agents_dir = repo_root / "agents"
    logs: List[Path] = [repo_root / "agents" / agent_name / "session" / "uncommitted-edits.jsonl"]
    sess_dir = repo_root / "agents" / agent_name / "sessions"
    if sess_dir.is_dir():
        try:
            for sub in sorted(sess_dir.iterdir()):
                p = sub / "uncommitted-edits.jsonl"
                if p.is_file():
                    logs.append(p)
        except OSError:
            pass
    # : read other agents' agent-level ledgers too, so a foreign sid
    # on a co-resident agent's row is visible (the CORROBORATED state).
    if agents_dir.is_dir():
        try:
            for peer in sorted(agents_dir.iterdir()):
                if not peer.is_dir() or peer.name == agent_name:
                    continue
                peer_ledger = peer / "session" / "uncommitted-edits.jsonl"
                if peer_ledger.is_file():
                    logs.append(peer_ledger)
        except OSError:
            pass
    for lg in logs:
        try:
            with open(lg, "rb") as fh:
                for raw in fh:
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    f = row.get("file")
                    if not isinstance(f, str):
                        continue
                    f = f.replace("\\", "/")
                    # Match both absolute and repo-relative forms.
                    rel = f
                    if f.startswith("/"):
                        try:
                            rel = str(Path(f).relative_to(repo_root))
                        except ValueError:
                            continue
                    if rel not in wanted:
                        continue
                    mt = row.get("mtime")
                    if not isinstance(mt, (int, float)) or isinstance(mt, bool):
                        continue
                    cur = out.get(rel)
                    if cur is None or mt > cur.get("_mt", -1.0):
                        row["_mt"] = float(mt)
                        out[rel] = row
        except OSError:
            continue
    return out


def _check_override_evidence(override: str, dirty: List[str], repo_path: Path,
                             agent_name: str, sid: str) -> dict:
    """Test an override's attribution claim against mtime + edit-record evidence.

    Returns:
        {"falsified": bool, "unattributed": [str, ...], "dirty_files": [str, ...],
         "evidence": [str, ...], "checked": bool}
    `checked` is False when the reason names no attributable claim (a normal
    override, e.g. "PR #N open") or the evidence is unreadable — those waive as
    before. `falsified` True means at least one dirty file's mtime is AFTER the
    Body started_at AND an edit record names THIS Body's session — the claim is
    contradicted. `unattributed` lists files whose mtime is after the Body
    started but no edit record proves self-authorship (absence is not proof,
    rb-1794 / rb-12528); the caller records a waive when the list is non-empty.
    """
    out: Dict[str, object] = {"falsified": False, "unattributed": [],
                              "dirty_files": list(dirty), "evidence": [], "checked": False}
    ev: List[str] = []
    reason = (override or "").strip()
    if not dirty:
        return out
    peer_claim = bool(_OVERRIDE_PEER_RE.search(reason))
    no_changes = bool(_OVERRIDE_NO_CHANGES_RE.search(reason))
    if not (peer_claim or no_changes):
        return out  # an ordinary override ("PR #N open") — nothing to falsify
    out["checked"] = True
    started = _body_started_at(agent_name, sid, repo_path)
    if started is None:
        ev.append("no Body started_at could be read — attribution claim NOT checked (fail-open)")
        out["evidence"] = ev
        return out
    ev.append(f"Body started_at: {dt.datetime.fromtimestamp(started, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}")
    named = _ledger_naming(agent_name, repo_path, dirty)
    repo_root = Path(repo_path).resolve()
    falsified = False
    unattributed: List[str] = []
    for rel in dirty:
        try:
            mtime = (repo_root / rel).lstat().st_mtime
        except OSError:
            continue
        mt_str = dt.datetime.fromtimestamp(mtime, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        row = named.get(rel)
        row_sid = (row or {}).get("sid", "")
        row_ts = (row or {}).get("edit_ts", "")
        after_start = mtime >= started
        # CORROBORATED: a non-empty, foreign sid on a row naming the file is
        # positive proof of another-session authorship (Decision 1).
        named_other = bool(row_sid) and row_sid != sid
        # CONTRADICTED: a non-empty, self sid after started_at proves self-authorship.
        named_self = bool(row_sid) and row_sid == sid
        if named_other:
            ev.append(f"OK {rel}: newest edit record names session {row_sid} at {row_ts} "
                      f"(mtime {mt_str}) — another session's work.")
        elif not after_start:
            ev.append(f"OK {rel}: mtime {mt_str} is BEFORE the Body started — not this Body's "
                      f"work; the attribution stands.")
        elif after_start and named_self:
            falsified = True
            ev.append(f"FALSIFIED {rel}: mtime {mt_str} is AFTER the Body started, and an "
                      f"edit record names THIS session ({row_sid}) at {row_ts} — the file "
                      f"is this Body's own work.")
        elif row is not None and not row_sid:
            # UNATTRIBUTED: the recorder saw a Write/Edit tool call but could
            # not attribute it to a session (empty sid). This is the Bash-
            # recorder gap (rb-1761); absence of a session id is NOT proof of
            # self-authorship (rb-1794, rb-12528).
            unattributed.append(rel)
            cands = row.get("candidates")
            cands = ([c for c in cands if isinstance(c, str) and c]
                     if isinstance(cands, list) else [])
            if cands:
                detail = (f"names no writer: it lists {len(cands)} sessions that had a shell "
                          f"call in flight when the file changed "
                          f"({', '.join(c[:8] for c in cands)}"
                          + ("; the closing session is one of them" if sid and sid in cands
                             else "")
                          + ")")
            else:
                detail = "names no session"
            ev.append(f"UNATTRIBUTED {rel}: mtime {mt_str} is after the Body started; the "
                      f"newest edit record ({row_ts}) {detail} — the recorder could not "
                      f"attribute the write (Bash-tool gap, rb-1761). Not proven "
                      f"either way; the claim cannot be verified.")
        elif after_start:
            # No edit record at all for this file. Absence is not proof
            # (rb-1794: absence → keep, never absence → drop; rb-12528).
            unattributed.append(rel)
            ev.append(f"UNATTRIBUTED {rel}: mtime {mt_str} is after the Body started but "
                      f"no edit record names it — the authorship log is incomplete "
                      f"(rb-1794); cannot prove self-authorship or another writer.")
    if peer_claim and no_changes:
        ev.append("The reason both attributes the files to another session AND says this unit "
                  "changed no files; the two are contradictory.")
    out["falsified"] = falsified
    out["unattributed"] = unattributed
    out["evidence"] = ev
    return out


def _log_override(world_dir: Path, agent_name: str, goal_id: str,
                  justification: str, dirty_files: List[str],
                  halves: Optional[dict] = None,
                  blockers: Optional[List[str]] = None,
                  attribution: Optional[dict] = None,
                  override_evidence: Optional[dict] = None,
                  own_commits: Optional[dict] = None) -> None:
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
    if override_evidence is not None:
        record["override_evidence"] = override_evidence
    # : who lands the commits that name this goal (landing_answer), so the
    # list of work closed before it landed is one read of this ledger.
    if own_commits is not None:
        record["own_commits"] = own_commits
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


def _override_refusal_record(goal_id: str, evidence: dict, override: str) -> dict:
    """The audit row for an override the evidence check refused ().

    The verdict is `refused-unattributed-override` when every refused file is one whose
    newest edit record names no session, and `refused-falsified-override` otherwise, so a
    count of false claims leaves out a claim the records could neither show nor refute.
    `dirty_files` is the whole set the claim was about (guard-5593).
    """
    unattributed = list(evidence.get("unattributed") or [])
    only_unattributed = bool(unattributed) and not evidence.get("falsified")
    return {
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "gate": "uncommitted-work-override-evidence",
        "verdict": ("refused-unattributed-override" if only_unattributed
                    else "refused-falsified-override"),
        "goal_id": goal_id,
        "justification": override[:400],
        "evidence": evidence.get("evidence", [])[:40],
        "dirty_files": evidence.get("dirty_files", []),
        "unattributed_files": unattributed,
    }


def _gate_block_log(goal_id: str, evidence: dict, override: str) -> None:
    """Audit row for an override the evidence check refused ().

    Best-effort: a failure to write never turns a refusal into a pass.
    """
    record = _override_refusal_record(goal_id, evidence, override)
    try:
        from _gate_log import log as _glog
        _glog("uncommitted-work-gate", "block",
              caller="evaluate (override-evidence check)",
              trigger_matched=record["verdict"][len("refused-"):], extra=record)
    except Exception:  # noqa: BLE001 — audit is best-effort, never the refusal
        pass


def _own_commit_block_log(goal_id: str, override: Optional[str], problem: str,
                          commits: List[str]) -> None:
    """Count a refusal an override could not lift, so the rule can be tuned from the
    gate firings. Best-effort, like _gate_block_log."""
    try:
        from _gate_log import log as _glog
        _glog("uncommitted-work-gate", "block", caller="evaluate (who lands it)",
              trigger_matched="own-commit-unlanded",
              extra={"goal_id": goal_id, "justification": (override or "")[:400],
                     "problem": problem, "commits": commits[:20]})
    except Exception:  # noqa: BLE001 — audit is best-effort, never the refusal
        pass


# , . A goal whose own commit is not on the branch it must
# reach is not done, so no override text waives a commit whose message names the
# closing goal, whoever wrote the text: the automatic "auto: ..." reasons of
# iteration-close.sh (a drained close included) or a typed one ("PR #7 open"). The
# closer answers the one question that matters, who lands it, in a form the gate
# can check:
#   carried-by: <goal id>   another OPEN goal lands it, and its record says so
#   never-lands: <why>      dropped or replaced; nobody will land it
# Anything else is refused, and the remedy is to land it now or to keep the goal
# open. Every other finding (dirty files, another goal's commit) is waived as before.
# Rationale (WHY, with the measured closes): core/config/rationale/close-needs-a-landing.md
_CARRIED_BY_RE = re.compile(r"\bcarried-by:\s*(\S+)", re.IGNORECASE)
# A goal somebody is due to work on. A parked goal can hold what another left open
# (closure_evidence.CARRIER_STATUSES), but it lands nothing.
_LANDING_STATUSES = ("pending", "in-progress")
_NEVER_LANDS_RE = re.compile(r"\bnever-lands:\s*([^\s<][^\n]{11,})", re.IGNORECASE)


def _carrier_record(gid: str, world_dir: Optional[Path],
                    agent_name: str) -> Optional[dict]:
    """The record of goal gid in the world queue or the closing agent's own, or None
    when neither holds it. Raises when no queue could be read at all."""
    from _fresh_read import refresh_for_read
    stores: List[Path] = []
    if world_dir is not None:
        stores.append(Path(world_dir) / "aspirations.jsonl")
    if agent_name:
        from _paths import agent_dir
        stores.append(Path(agent_dir(agent_name)) / "aspirations.jsonl")
    needle = json.dumps(gid)
    read_any = False
    torn = 0
    for p in stores:
        refresh_for_read(p, label="uncommitted-work-gate carrier")
        if not p.is_file():
            continue
        with open(p, encoding="utf-8") as fh:
            read_any = True
            for line in fh:
                if needle not in line:
                    continue
                # One torn line must not hide the carrier's readable record further on.
                try:
                    goals = json.loads(line).get("goals") or []
                except (ValueError, AttributeError):
                    torn += 1
                    continue
                for g in goals:
                    if g.get("id") == gid:
                        return g
    if not read_any:
        raise OSError("no goal queue could be read")
    if torn:
        raise ValueError(f"{torn} torn queue line(s) name {gid} and no readable one holds it")
    return None


def _names(rec: Any, goal_id: str, shas: List[str]) -> bool:
    """Whether any key or text value in rec names goal_id or one of the commits as a
    whole token. A longer id that starts with goal_id (g-306-718 for g-306-71, a suffix
    id g-306-71-a) is another goal, and a hex run is a commit only when the commit's sha
    starts with it. Each text is read as written, not as JSON: escaped, a line break
    before the id reads as the letter n and hid an id that starts a line."""
    if isinstance(rec, dict):
        return any(_names(k, goal_id, shas) or _names(v, goal_id, shas) for k, v in rec.items())
    if isinstance(rec, (list, tuple)):
        return any(_names(v, goal_id, shas) for v in rec)
    if not isinstance(rec, str):
        return False
    if re.search(r"(?<![A-Za-z0-9_])" + re.escape(goal_id)
                 + r"(?![A-Za-z0-9_]|-[a-z](?![A-Za-z0-9_]))", rec):
        return True
    runs = [r.lower() for r in re.findall(r"(?<![A-Za-z0-9_])[0-9a-fA-F]{7,40}(?![A-Za-z0-9_])", rec)]
    return any(sha.lower().startswith(r) for sha in shas for r in runs)


def _left_here(goal_id: str, world_dir: Optional[Path]) -> Dict[str, str]:
    """{sha: goal} of the commits earlier closes left to goal_id ("carried-by: <goal_id>"
    in their audit rows). Without this the promise to land them ends where the goal that
    made it closes. A ledger that cannot be read vetoes nothing, and says so."""
    out: Dict[str, str] = {}
    if not goal_id or world_dir is None:
        return out
    ledger = Path(world_dir) / "uncommitted-work-overrides.jsonl"
    needle = json.dumps(goal_id)
    try:
        from _fresh_read import refresh_for_read
        refresh_for_read(ledger, label="uncommitted-work-gate left-here")
        if not ledger.is_file():
            return out
        with open(ledger, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if needle not in line or '"carried-by"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                own = row.get("own_commits") or {}
                if own.get("carrier") == goal_id:
                    for c in own.get("commits") or []:
                        out.setdefault(str(c).rsplit(":", 1)[-1], str(row.get("goal_id")))
    except Exception as exc:  # noqa: BLE001 — a gate that cannot probe must not veto
        print(f"[uncommitted-gate] NOTE: the commits left to {goal_id} by earlier closes were "
              f"NOT read ({type(exc).__name__}: {exc})", file=sys.stderr)
    return out


def _on_a_remote_branch(repo: str, sha: str) -> Optional[bool]:
    """Whether a remote-tracking branch holds the commit. None when git cannot say."""
    try:
        r = subprocess.run(["git", "-C", repo, "for-each-ref", "--count=1", "--contains", sha,
                            "--format=%(refname)", "refs/remotes"],
                           capture_output=True, text=True, timeout=15)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return bool(r.stdout.strip()) if r.returncode == 0 else None


def landing_answer(override: Optional[str], goal_id: str, commits: List[tuple],
                   world_dir: Optional[Path], agent_name: str = "") -> dict:
    """What an override says about commits, the (repo, sha) pairs whose messages name goal_id.

    Returns {"ok", "kind", "carrier", "why", "problem"}. ok is False when the text
    gives no answer, or one the goal queue or the repo contradicts, and problem says which.
    A queue or a repo that cannot be read never refuses: the answer stands, and for the
    queue it is marked unchecked."""
    out: dict = {"ok": False, "kind": None, "carrier": None, "why": None, "problem": None}
    text = (override or "").strip()
    m = _CARRIED_BY_RE.search(text)
    if m:
        gid = m.group(1).strip("\"'.,;:()<>")
        out.update(kind="carried-by", carrier=gid)
        if not GOAL_ID_ANCHORED_WIDE.match(gid):
            out["problem"] = f"'{gid}' is not a goal id"
            return out
        if gid == goal_id:
            out["problem"] = f"{gid} is the goal being closed, and a closed goal lands nothing"
            return out
        # Whoever takes the carrier works on another box, where an unpushed commit does
        # not exist.
        local = [sha[:10] for repo, sha in commits if _on_a_remote_branch(repo, sha) is False]
        if local:
            out["problem"] = (f"{', '.join(local)} is only on this box's disk, so {gid} cannot "
                              "land it; push its branch first")
            return out
        try:
            rec = _carrier_record(gid, world_dir, agent_name)
        except Exception as exc:  # noqa: BLE001 — an unreadable queue is not a wrong answer
            out.update(ok=True, why=f"carrier NOT checked: {type(exc).__name__}: {exc}"[:200])
            return out
        if rec is None:
            out["problem"] = f"no goal {gid} is in the world queue or this agent's own"
        elif rec.get("status") not in _LANDING_STATUSES:
            out["problem"] = f"{gid} is {rec.get('status')}, so nobody will land this from it"
            if rec.get("status") == "candidate":
                out["problem"] += " (parked): land it yourself, or raise that goal to HIGH, which commits it"
        else:
            if _names(rec, goal_id, [sha for _, sha in commits]):
                out["ok"] = True
            else:
                out["problem"] = (f"{gid} names neither {goal_id} nor the commit, so whoever "
                                  "takes it cannot know this work waits there; write the pull "
                                  f"request and {goal_id} into its progress_note first")
        return out
    m = _NEVER_LANDS_RE.search(text)
    if m:
        out.update(ok=True, kind="never-lands", why=m.group(1).strip()[:400])
        return out
    out["problem"] = "it does not say who lands them"
    return out


def evaluate(*, goal_id: str, override: Optional[str], repo_path: Path,
             world_dir: Optional[Path], agent_name: str = "",
             body_role: Optional[str] = None,
             scan_budget_s: Optional[float] = None,
             sids: Optional[set] = None,
             edit_log: Optional[Path] = None,
             since_ts: Optional[float] = None,
             worker_attribution: Optional[dict] = None,
             sid: Optional[str] = None,
             dry_run: bool = False) -> dict:
    """Run the gate. Pure function for the decision; explicit side effect on override
    (the audit row), which dry_run=True leaves out: the early pass asks what the status
    write will decide, and the status write writes the row.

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
    # for every role. Overridable like everything else here, with one exception
    # (): a commit that names this goal, or that an earlier close left to it,
    # is waived only by an override that says who lands it (landing_answer, below).
    scan: dict = {}
    roots = _delivery_repo_roots(world_dir)
    left_here = _left_here(goal_id or "", world_dir) if roots else {}
    stranded = get_stranded_repos(roots,
                                  goal_id=goal_id or "", world_dir=world_dir,
                                  budget_s=scan_budget_s, report=scan,
                                  sids=sids, edit_log=edit_log, since_ts=since_ts,
                                  left_here=left_here)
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

    # The commits this goal has to land and that have not landed (the census cut to
    # stranded_attributed_commits, the dirty_tracked arm dropped), and what the override
    # says about them. One list is both the decision and what refusal_body shows, so the
    # two cannot disagree. Worked out before the override evidence check, so a refusal
    # for a falsified claim still says whether the commits were answered: complete-by
    # reads only this half and would otherwise close past it.
    own_stranded = [dict(f, stranded_commits=f["stranded_attributed_commits"],
                         dirty_tracked=[])
                    for f in stranded if f.get("stranded_attributed_commits")]
    answer: Optional[dict] = None
    if own_stranded and effective_override is not None:
        answer = landing_answer(
            effective_override, goal_id,
            sorted({(f["repo"], c) for f in own_stranded for c in f["stranded_commits"]}),
            world_dir, agent_name)
    own_stranded_blocks = bool(own_stranded) and not (answer or {}).get("ok")
    if own_stranded_blocks and answer is not None and not dry_run:
        _own_commit_block_log(goal_id, effective_override, answer["problem"],
                              [f"{f['repo']}:{c}" for f in own_stranded
                               for c in f["stranded_commits"]])

    # OVERRIDE EVIDENCE CHECK (, ). An override whose
    # reason attributes a dirty path to another session, or says the unit changed
    # no files, is tested against the path's mtime vs the closing Body's
    # started_at and the edit records naming the path. A claim the evidence
    # CONTRADICTS (self-sid after start) is REFUSED. When all dirty files are
    # UNATTRIBUTED (no record proves self-authorship, rb-1794 / rb-12528), the
    # closer's override IS the evidence: the gate PASSES with a recorded
    # unattributed-waive verdict (Decision 2, ). A truthful claim
    # no longer waits on the other session's commit.
    override_evidence: Optional[dict] = None
    if effective_override is not None and dirty:
        try:
            override_evidence = _check_override_evidence(
                effective_override, dirty, repo_path, agent_name, sid or "")
        except Exception as exc:  # noqa: BLE001 — the check fails open, never crashes a close
            override_evidence = {"falsified": False, "checked": False,
                                 "unattributed": [], "dirty_files": [],
                                 "evidence": [f"check error: {exc}"]}
        if override_evidence.get("falsified"):
            # CONTRADICTED: an edit record names THIS session after the Body
            # started. The claim is false. Refuse.
            lines = [f"uncommitted-work-gate: REFUSED: the --override-uncommitted reason for "
                     f"{goal_id} is CONTRADICTED by the evidence on this box:"]
            lines += [f"  {e}" for e in override_evidence.get("evidence", [])]
            lines += ["Reason given: " + effective_override.strip()[:200],
                      "Remedy: commit the files (or revert them), or pass an override the "
                      "evidence supports — the dirty files above changed AFTER this Body "
                      "started and an edit record names THIS session, so they are this "
                      "unit's work (g-378-18695, g-378-19131).",
                      "Never commit or revert a file this unit did not write: if another "
                      "session wrote a file above, retry after that session has committed it."]
            print("\n".join(lines), file=sys.stderr)
            try:
                _gate_block_log(goal_id, override_evidence, effective_override)
            except Exception:  # noqa: BLE001 — the audit row is best-effort, never the refusal
                pass
            return {
                "would_block": True,
                "dirty_framework_files": dirty,
                "repo_path": str(repo_path),
                "goal_id": goal_id,
                "override_applied": None,
                "override_refused": True,
                "override_evidence": override_evidence,
                "own_stranded_repos": own_stranded if own_stranded_blocks else [],
                "override_not_accepted": effective_override if own_stranded_blocks else None,
                "landing_answer": answer,
                "undelivered_framework_files": undelivered,
                "delivery_would_block": delivery_blocks,
                "body_role": role,
                "stranded_repos": stranded,
                "stranded_would_block": stranded_blocks,
                "scan_incomplete": (scan if scan.get("probed", 0) < scan.get("total", 0)
                                    else None),
            }
        if override_evidence.get("unattributed"):
            # Decision 2 (): all dirty files are UNATTRIBUTED — no
            # record proves self-authorship. The closer's override attests to
            # the evidence gap. Recorded waive: PASS with a distinct verdict in
            # the audit trail. Never commit or revert a file this unit did not
            # write; if another session wrote a file above, it should have
            # committed it already (rb-1794, rb-12528).
            unattr = override_evidence["unattributed"]
            ev_lines = override_evidence.get("evidence", [])
            print(f"[uncommitted-gate] NOTE override-evidence: UNATTRIBUTED-WAIVE for "
                  f"{goal_id}: {len(unattr)} file(s) changed after Body start but no "
                  f"edit record proves self-authorship (rb-1794, rb-12528):", file=sys.stderr)
            for e in ev_lines:
                print(f"[uncommitted-gate] NOTE override-evidence: {e}", file=sys.stderr)
            print(f"[uncommitted-gate] NOTE override-evidence: the closer's override is "
                  f"the evidence of the gap. Files: {', '.join(unattr[:20])}.", file=sys.stderr)
            override_evidence["waived"] = True
            override_evidence["waive_verdict"] = "unattributed-waive"
            override_evidence["waive_files"] = list(unattr)
        else:
            for e in (override_evidence or {}).get("evidence", []):
                print(f"[uncommitted-gate] NOTE override-evidence: {e}", file=sys.stderr)

    would_block = own_stranded_blocks or (
        (bool(dirty) or delivery_blocks or stranded_blocks)
        and effective_override is None)

    # A refused close waived nothing, so it writes no row. The row is written by the
    # retry whose override is accepted, and it says what that one waived.
    if effective_override is not None and not own_stranded_blocks and not dry_run \
            and (dirty or undelivered or stranded):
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
                attribution=worker_attribution,
                # , : name the override-evidence verdict
                # so an auditor sees whether the attribution claim was checked,
                # held, or waived. A recorded waive (Decision 2) carries the
                # waive_verdict and the file list.
                override_evidence=(None if override_evidence is None else {
                    "checked": override_evidence.get("checked", False),
                    "falsified": bool(override_evidence.get("falsified", False)),
                    "waived": bool(override_evidence.get("waived", False)),
                    "waive_verdict": override_evidence.get("waive_verdict"),
                    "unattributed_files": override_evidence.get("unattributed", []),
                    "evidence": (override_evidence.get("evidence") or [])[:10]}),
                own_commits=(None if answer is None else {
                    "kind": answer["kind"], "carrier": answer["carrier"],
                    "why": answer["why"],
                    "commits": sorted(f"{f['repo']}:{c}" for f in own_stranded
                                      for c in f["stranded_commits"])[:40]}))

    # The three pre-existing keys keep their exact names and semantics — the
    # daemon endpoints and aspirations.py read them positionally by name, and
    # `dirty_framework_files` must NOT start carrying undelivered paths (they
    # are a different failure with a different remedy: push, not commit).
    return {
        "would_block": would_block,
        "dirty_framework_files": dirty,
        "repo_path": str(repo_path),
        "goal_id": goal_id,
        "override_applied": None if own_stranded_blocks else effective_override,
        "override_evidence": override_evidence,
        "undelivered_framework_files": undelivered,
        "delivery_would_block": delivery_blocks,
        "body_role": role,
        "stranded_repos": stranded,
        "stranded_would_block": stranded_blocks,
        # , : the commits naming this goal that have not landed,
        # when they refuse the close; the override that did not say who lands them (None
        # when there was no override); and what it said.
        "own_stranded_repos": own_stranded if own_stranded_blocks else [],
        "override_not_accepted": effective_override if own_stranded_blocks else None,
        "landing_answer": answer,
        "left_here": left_here,      # {sha: the goal whose close left it to this one}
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
    # , : an override that did not say who lands this goal's own
    # commits still carried everything else (dirty files, another goal's commits), so
    # the refusal then names only those commits.
    own_repos = result.get("own_stranded_repos") or []
    own = {sha for f in own_repos for sha in f.get("stranded_commits") or []}
    left_here = result.get("left_here") or {}
    scoped = result.get("override_not_accepted") is not None
    if scoped:
        repos = own_repos
        dirty, delivery_blocks, undelivered = [], False, []
    else:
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
            "names_this_goal": sha in own and sha not in left_here,
            **({"left_to_this_goal_by": left_here[sha]} if sha in left_here else {}),
            "must_reach": fs[0].get("default_ref") or "the default branch",
        })
    tracked = {f["repo"]: f["dirty_tracked"] for f in repos if f.get("dirty_tracked")}
    local = [c for c in commits if not c["pushed"]]
    pushed = [c for c in commits if c["pushed"]]
    mine = [c for c in commits if c["names_this_goal"] or "left_to_this_goal_by" in c]
    pushed_other = [c for c in pushed if c not in mine]

    def _refs(cs):
        return ", ".join(sorted({c["must_reach"] for c in cs}))

    # One line per blocking KIND, and an override is offered only where the
    # gate's design says it is legitimate (guard-5593: the closer copies what this
    # text offers). Landing comes first and keeping the goal open second, because
    # both leave the work with an owner; the two override forms say who the owner is.
    blocking: dict = {}
    kinds, remedy = [], []
    if scoped:
        said = (result.get("landing_answer") or {}).get("problem") \
            or "it does not say who lands them"
        remedy.append(f"The override was not accepted for the commit(s) {goal_id} has to land: "
                      f"{said}. It carried everything else.")
    if dirty:
        blocking["dirty_framework_files"] = dirty
        kinds.append(f"{len(dirty)} uncommitted framework file(s)")
        remedy.append("Commit the uncommitted framework files if they are this "
                      "goal's work, then retry. If another goal or a partner owns "
                      "them, retry with --override-uncommitted \"<whose they are>\" "
                      "(audited). Never commit a change that is not meant to land "
                      "as \"wip\" to get past this check, it reaches main. "
                      "If nobody works on it here, park it: "
                      f"bash core/scripts/park-change.sh {goal_id} <file>..., "
                      "which saves it as a patch and puts the file back.")
    if delivery_blocks and undelivered:
        blocking["undelivered_framework_files"] = undelivered
        kinds.append(f"{len(undelivered)} committed but unpushed framework file(s)")
        remedy.append("Push the committed framework files, then retry.")
    if commits:
        blocking["commits"] = commits
        kinds.append(f"{len(commits)} commit(s) not on the branch they must reach")
    if local:
        remedy.append(f"Push the branch holding each LOCAL-only commit, open its PR "
                      f"into {_refs(local)}, merge it, then retry. Never push a commit whose "
                      "publication still needs someone's approval (a held draft, a write-up "
                      "for a public repository) just to pass this check: that decision "
                      "belongs to the goal that owns it.")
    if pushed:
        remedy.append(f"Merge the PR of each pushed commit's branch into "
                      f"{_refs(pushed)}, then retry. A branch with no PR needs one "
                      "opened first."
                      + (" For another goal's commit only: retry with "
                         "--override-uncommitted \"<whose it is>\" (audited)."
                         if pushed_other else ""))
    if mine:
        remedy += [
            f"Cannot merge it now (a review, an approval, a merge turn, a date)? Then {goal_id} "
            "is not done: "
            f"keep it open. Release it (aspirations-release.sh {goal_id} --source <world|agent> "
            "--reason \"<why>\" --reason-kind not-due) and defer it on what OPENS the merge, "
            "never on the merge itself: a goal waiting for its own merge is hidden from everyone "
            "who could do it.",
            f"Another open goal lands it? Push the branch, write the PR and {goal_id} into that "
            "goal's progress_note, then retry with --override-uncommitted \"carried-by: <its goal "
            "id>\".",
            "It will never land, or its content already reached the branch another way (a "
            "squash this gate could not match, the same change in another pull request)? Close "
            "its PR if one is open, then retry with --override-uncommitted "
            "\"never-lands: <why>\"."]
    if tracked:
        blocking["dirty_tracked"] = tracked
        kinds.append(f"modified tracked files in {len(tracked)} checkout(s)")
        remedy.append("Commit and deliver the modified tracked files, or revert "
                      "them, then retry.")
    if dirty or pushed or mine:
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
    if scoped:
        full = result.get("stranded_repos") or []
        not_blocking["carried_by_the_override"] = {
            "dirty_framework_files": len(result.get("dirty_framework_files") or []),
            "other_stranded_commits": sum(
                len(f.get("stranded_commits") or [])
                - len(f.get("stranded_attributed_commits") or []) for f in full),
            "dirty_tracked_files": sum(len(f.get("dirty_tracked") or [])
                                       for f in full),
        }
    omit = {"stranded_repos", "own_stranded_repos"} | (
        {"undelivered_framework_files"} if not delivery_blocks else set())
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


# ---------------------------------------------------------------------------
# The pass-path warning a capped scan must carry ()
# ---------------------------------------------------------------------------
# The refusal path (above) names what the capped scan did not probe; the pass
# path used to drop it. A close that PASSES under a partial census read as a
# pass on the whole census. This builds the plain-string entry the daemon's
# `warnings` list (and the wrapper's stderr re-emission) already consume, so
# surfacing it changes no exit code.
def scan_incomplete_warning(scan: Optional[dict]) -> Optional[str]:
    """One-line warning naming the unprobed checkout count, or None when the
    census ran to completion. Shape is pinned by test_capped_scan_pass_warning:
    a plain string callers can append verbatim."""
    if not scan:
        return None
    total = scan.get("total")
    probed = scan.get("probed")
    if total is None or probed is None:
        return None
    unprobed = total - probed
    if unprobed <= 0:
        return None
    budget = scan.get("budget_s", "?")
    first = (scan.get("first_unprobed") or [None])[0]
    named = f", first: {first}" if first else ""
    return (f"scan_incomplete: the cross-repo scan stopped at its {budget}s "
            f"budget after {probed} of {total} delivery checkouts "
            f"({unprobed} unprobed, fail-open for them){named} — the close "
            f"passed on a partial census; blockers may sit in the rest.")
