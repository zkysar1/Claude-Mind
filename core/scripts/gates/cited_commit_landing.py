"""cited_commit_landing.py — flag a closure row whose cited product-repo commit is on no remote ref ().

THE DEFECT. On 2026-12-19 g-398-02 closed at 20:42Z with one MET row citing one commit in each
of three product repos, in the shape "Source: git commit <sha> (<short name>), <sha> (<repo>),
<sha> (<repo>)". None of the three was on any remote ref of its repo, and the goal was reopened
57 minutes later (msg-20261219-213913-bravo-1051). Nothing at close time read a product-repo
commit: the uncommitted-work gate scans only the closing box's checkouts (rb-102895), the
post-close branch-landed advisory finds the goal's commits by subject and runs with --no-fetch,
and _delivery_gate.py releases on INCONCLUSIVE by design.

THE CHECK. Each MET row that names a commit (COMMIT_CUE_RE) is read for sha tokens: 7 to 40 hex
characters holding at least one digit and one letter, so an English word spelled in hex is not
one. A token right after a word that says it is something else (NOT_COMMIT_WORDS: an env prefix,
a digest) or right after a file name (that file's hash) is not read as a commit, and a token the
repo holds as a tree or a blob is reported as not_commit: replayed over 641 closes, five of the
six false flags were such tokens. Each sha is placed in a repo, in this order:
  1. the Mind repo holds the object: out of scope here (its commits ride iteration-push, and the
     branch-landed advisory reads them);
  2. exactly one product clone on this box holds the object;
  3. the product repo the row names nearest to the sha (a goal that spans repos names one sha
     per repo, guard-4248). A repo name goes to the sha it sits closest to on the line, so in
     the row above each repo name belongs to the sha just before it, and the first sha, whose
     short name is no repo's directory name, gets none.
A sha no step places is reported as unplaced, never flagged: nothing says which repo to ask.

Each placed (sha, repo) pair is then read by two instruments that fail differently:
  git    fetch every published namespace (NAMESPACES) into refs/remotes/_land/<ns>/ with
         explicit destination refspecs (guard-5538: a single-branch refspec hides every other
         branch, and a bare `git fetch origin <branch>` moves only FETCH_HEAD), then list the
         remote-tracking refs that contain the sha (a ref whose branch the remote has since
         deleted is never pruned here and still counts, which errs toward a pass);
  forge  GET commits/<sha>, and when the forge knows it, the pull requests that contain it. A
         squash-merged PR whose branch was deleted leaves the original commit on no branch while
         its content shipped (guard-4502, rb-5905); the PR read tells that case apart.
FLAGGED only when both say no: the fetch succeeded, no remote-tracking ref holds the sha (or the
object is absent after it), and the forge answers 422 for it. Every read that could not settle
the question is a warning and never a flag: a failed fetch stays advisory.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from gates.closure_evidence import URL_RE, parse_rows

Runner = Callable[[List[str]], Tuple[int, str, str]]

SHA_RE = re.compile(r"(?<![\w/.:#-])([0-9a-f]{7,40})(?![\w/-])")
COMMIT_CUE_RE = re.compile(
    r"\b(?:commits?|committed|shas?|pushed|merged|cherry-?pick(?:ed)?|landed)\b", re.IGNORECASE)
# Left out on purpose: "id" ("commit id <sha>"), and "tree" and "blob" ("the merged dev tree <sha>"
# named a commit in the replay); a real tree or blob object is caught by its type in probe().
NOT_COMMIT_WORDS = frozenset({"digest", "sha256", "md5", "etag", "checksum", "fingerprint",
                              "prefix", "env", "environment", "uuid"})
_WORD_BEFORE_RE = re.compile(r"([\w./-]+)[\s()\[\]:=,]*$")
# A known extension only: "mergeCommit.oid <sha>" named a commit in the replay.
_FILE_NAME_RE = re.compile(r"\.(?:py|sh|ts|tsx|js|jsx|mjs|json|md|ya?ml|txt|jar|lua|java|kt|go|rs|toml|"
                           r"cfg|conf|ini|csv|log|html|css|xml|gz|zip|tar|tgz|whl|png|pdf)$", re.IGNORECASE)
NAMESPACES = ("heads", "unpushed", "rescue", "workers", "archive")
MIRROR = "refs/remotes/_land"
FETCH_TIMEOUT = 120
FORGE_TIMEOUT = 30
SLUG_RE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")

def run_cmd(argv: List[str], timeout: int = FETCH_TIMEOUT) -> Tuple[int, str, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, "", f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout, p.stderr


def is_sha_token(tok: str) -> bool:
    return any(c.isdigit() for c in tok) and any(c in "abcdef" for c in tok)


def names_a_commit(text: str, start: int) -> bool:
    """False when the word just before the token says it is something else: one of
    NOT_COMMIT_WORDS, or a file name (a hash written after a file is that file's)."""
    m = _WORD_BEFORE_RE.search(text[max(0, start - 80):start])
    word = m.group(1).lower() if m else ""
    return word not in NOT_COMMIT_WORDS and not _FILE_NAME_RE.search(word)


def _name_spans(line: str, names: Iterable[str]) -> List[Tuple[int, str]]:
    """(position, repo) for each whole-word repo name on the line."""
    found = []
    for name in names:
        for m in re.finditer(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", line, re.IGNORECASE):
            found.append((m.start(), name))
    return found


def cited_shas(note: str, repo_names: Iterable[str] = ()) -> List[dict]:
    """One entry per (MET row, sha): {"row", "sha", "hints"}. hints are the repo names this
    sha is the nearest sha to on its line."""
    names = sorted(set(repo_names))
    out: List[dict] = []
    seen = set()
    for row in parse_rows(note or "")["rows"]:
        if row["status"] != "MET" or not COMMIT_CUE_RE.search(row["text"]):
            continue
        for line in row["text"].splitlines():
            clean = URL_RE.sub(lambda m: " " * len(m.group(0)), line)
            toks = [(m.start(), m.end(), m.group(1)) for m in SHA_RE.finditer(clean)
                    if is_sha_token(m.group(1))]
            if not toks:
                continue
            hints: Dict[str, set] = {t[2]: set() for t in toks}
            for pos, name in _name_spans(clean, names):
                nearest = min(toks, key=lambda t: min(abs(pos - t[0]), abs(pos - t[1])))
                hints[nearest[2]].add(name)
            # A token that is not a commit still took its part above, so a repo name beside it
            # is not handed to a sha further away.
            for s, _e, tok in toks:
                if not names_a_commit(clean, s) or (row["n"], tok) in seen:
                    continue
                seen.add((row["n"], tok))
                out.append({"row": row["n"], "sha": tok, "hints": sorted(hints[tok])})
    return out


def product_clones(roots: Iterable[str]) -> Dict[str, str]:
    """Directory name -> path for every git checkout one or two levels under each root."""
    clones: Dict[str, str] = {}
    for root in roots:
        base = Path(root)
        if not base.is_dir():
            continue
        for depth in ("*", "*/*"):
            for d in sorted(base.glob(depth)):
                if (d / ".git").exists() and d.name not in clones:
                    clones[d.name] = str(d)
    return clones


def has_commit(repo: str, sha: str, git: Runner) -> bool:
    rc, _o, _e = git(["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"])
    return rc == 0


def object_type(repo: str, sha: str, git: Runner) -> Optional[str]:
    rc, out, _e = git(["git", "-C", repo, "cat-file", "-t", sha])
    return out.strip() if rc == 0 else None


def _origin(repo: str, git: Runner) -> Optional[str]:
    rc, out, _e = git(["git", "-C", repo, "remote", "get-url", "origin"])
    url = out.strip().rstrip("/")
    return url[:-4] if rc == 0 and url.endswith(".git") else (url if rc == 0 and url else None)


def place(entry: dict, clones: Dict[str, str], mind_root: str, git: Runner) -> dict:
    sha = entry["sha"]
    if has_commit(mind_root, sha, git):
        return {"scope": "mind"}
    holders = [n for n, p in clones.items() if has_commit(p, sha, git)]
    # Two checkouts of one repo (a second clone, a worktree beside it) are one repo, not two.
    origins = {_origin(clones[n], git) or n for n in holders}
    if holders and len(origins) == 1:
        return {"scope": "product", "repo": holders[0], "by": "object on this box"}
    if holders:
        return {"scope": "unplaced", "why": f"clones of {len(origins)} repos on this box hold it ({', '.join(holders[:3])})"}
    named = [h for h in entry.get("hints") or [] if h in clones]
    if len(named) == 1:
        return {"scope": "product", "repo": named[0], "by": "the repo the row names beside it"}
    if named:
        return {"scope": "unplaced", "why": f"the row names {len(named)} repos beside it"}
    return {"scope": "unplaced", "why": "no clone on this box holds it and the row names no repo beside it"}


def fetch_published(repo: str, git: Runner) -> Tuple[bool, str]:
    specs = [f"+refs/{ns}/*:{MIRROR}/{ns}/*" for ns in NAMESPACES]
    rc, _o, err = git(["git", "-C", repo, "fetch", "--quiet", "--no-tags", "origin", *specs])
    return rc == 0, (err.strip().splitlines() or [""])[-1][:200]


def containing_remote_refs(repo: str, sha: str, git: Runner) -> Optional[List[str]]:
    rc, out, _e = git(["git", "-C", repo, "for-each-ref", "--contains", sha,
                       "--format=%(refname)", "refs/remotes/"])
    return [r for r in out.split() if r] if rc == 0 else None


def forge_slug(repo: str, git: Runner) -> Optional[str]:
    rc, out, _e = git(["git", "-C", repo, "remote", "get-url", "origin"])
    m = SLUG_RE.search(out.strip()) if rc == 0 else None
    return f"{m.group(1).split('@')[-1]}/{m.group(2)}" if m else None


def forge_read(slug: str, sha: str, gh: Runner) -> dict:
    """{"known": True, "prs": [...]} | {"known": False} | {"known": None, "why": ...}."""
    rc, out, err = gh(["gh", "api", f"repos/{slug}/commits/{sha}", "--jq", ".sha"])
    if rc != 0:
        text = f"{out} {err}"
        if "No commit found for SHA" in text or "HTTP 422" in text:
            return {"known": False}
        return {"known": None, "why": (err.strip().splitlines() or ["the forge read failed"])[-1][:160]}
    full = out.strip()
    rc, out, err = gh(["gh", "api", f"repos/{slug}/commits/{full}/pulls",
                       "--jq", "[.[] | {number, state, merged: (.merged_at != null)}]"])
    if rc != 0:
        return {"known": True, "prs": None, "why": "the pull-request read failed"}
    try:
        prs = json.loads(out or "[]")
    except ValueError:
        return {"known": True, "prs": None, "why": "the pull-request read was not JSON"}
    return {"known": True, "prs": prs if isinstance(prs, list) else None}


def probe(sha: str, repo_path: str, git: Runner, gh: Runner, fetched: Dict[str, Tuple[bool, str]]) -> dict:
    """state: on_ref | not_commit | flagged | warn, with what each instrument said."""
    if repo_path not in fetched:
        fetched[repo_path] = fetch_published(repo_path, git)
    fetch_ok, fetch_detail = fetched[repo_path]
    kind = object_type(repo_path, sha, git)
    if kind in ("tree", "blob"):
        return {"state": "not_commit", "why": f"{sha} names a {kind} in this repo, not a commit"}
    present = kind in ("commit", "tag")
    refs = containing_remote_refs(repo_path, sha, git) if present else []
    if refs:
        return {"state": "on_ref", "refs": refs[:3], "ref_count": len(refs)}
    slug = forge_slug(repo_path, git)
    forge = forge_read(slug, sha, gh) if slug else {"known": None, "why": "origin is not a forge remote"}
    git_said = ("the object is in this clone but no remote-tracking ref contains it" if present
                else "the object is in no published namespace")
    if forge.get("known") is True and forge.get("prs"):
        pr = forge["prs"][0]
        return {"state": "on_ref", "refs": [f"pull request #{pr.get('number')} ({pr.get('state')}"
                                            f"{', merged' if pr.get('merged') else ''})"], "ref_count": 0}
    if not fetch_ok:
        return {"state": "warn", "why": f"the fetch of the published namespaces failed ({fetch_detail}); "
                f"{git_said} as far as this clone knows, and the forge said "
                f"{_forge_words(forge)}: not checked, so not flagged"}
    if forge.get("known") is False:
        return {"state": "flagged", "why": f"{git_said} after a fetch of {', '.join(NAMESPACES)}, "
                "and the forge answers 422 (no commit found) for it"}
    if forge.get("known") is True:
        return {"state": "warn", "why": f"{git_said}, but the forge holds the commit on no branch and no "
                "pull request: read its content on the base branch before calling it lost (guard-4502)"}
    return {"state": "warn", "why": f"{git_said}; the forge read did not settle it ({forge.get('why')}), "
            "so this is one signal and not a flag"}


def _forge_words(forge: dict) -> str:
    if forge.get("known") is False:
        return "422 (no commit found)"
    if forge.get("known") is True:
        return "it holds the commit"
    return f"nothing usable ({forge.get('why')})"


def landing_path(repo: str, sha: str) -> str:
    return (f"push the branch that holds {sha} to {repo}'s origin, then open a pull request to its dev "
            "branch and take it through the merge turn; or, if the work was abandoned, mark the row "
            f"NOT MET and defer it to the goal that carries it. If {sha} is no commit at all, write what "
            "it is right before it (env, prefix, digest), which this check reads as not a commit")


def evaluate(note: str, *, clones: Dict[str, str], mind_root: str,
             git: Runner = run_cmd, gh: Runner = None) -> dict:
    gh = gh or (lambda argv: run_cmd(argv, FORGE_TIMEOUT))
    cites = cited_shas(note, clones.keys())
    # read_at: a flag means "on no remote ref as of this read", never "absent" (rb-13190).
    out = {"cited": len(cites), "mind": 0, "unplaced": [], "on_ref": [], "not_commit": [], "flagged": [],
           "warn": [], "read_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    fetched: Dict[str, Tuple[bool, str]] = {}
    for c in cites:
        where = place(c, clones, mind_root, git)
        if where["scope"] == "mind":
            out["mind"] += 1
            continue
        if where["scope"] == "unplaced":
            out["unplaced"].append({"row": c["row"], "sha": c["sha"], "why": where["why"]})
            continue
        repo = where["repo"]
        res = probe(c["sha"], clones[repo], git, gh, fetched)
        item = {"row": c["row"], "sha": c["sha"], "repo": repo, "placed_by": where["by"], **res}
        if res["state"] == "flagged":
            item["landing_path"] = landing_path(repo, c["sha"])
        out[res["state"]].append(item)
    return out
