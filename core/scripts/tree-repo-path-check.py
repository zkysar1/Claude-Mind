#!/usr/bin/env python3
"""Find knowledge-tree references to repo files that no longer exist.

tree-code-ref-drift.py checks that a `File.ext:LINE` citation still points at
the right LINE. This checks the step before it: that a cited FILE still exists
at all. The drift scanner reports a citation of a vanished file `unresolved`,
which by design is not a finding, and a plain path citation (no `:LINE`) is
scanned by nothing else — so a node citing a file its repo has since renamed
or deleted reads as valid forever.

Two citation forms are checked:

  url    https://github.com/<owner>/<repo>/blob|tree/<ref>/<path>, into any
         repo with a local clone
  bare   a repo-relative path to a FILE (last segment has an extension) or an
         explicit directory (trailing `/`), optionally `/`-prefixed, whose first
         segment is a top-level entry of a local clone. Extension-less tokens
         are skipped: `memory/persistence` is prose far more often than it is a
         path, and a noisy lead list is one nobody reads. When several clones
         share the first segment (`docs/`, `core/`), every one is tried, this
         Mind's first, and only a verdict backed by history is reported — an
         absent path there may simply belong to another repo. A first segment
         that is a tree L1 directory, a virtual prefix (`world/`, `meta/`) or
         the agents directory is never read as a repo path — the tree validator
         owns the first, and the others are per-box state, not repo content.

Clones are found under PROJECT_ROOT and every AGENT_WRITE_PATH root (the root
itself, or one directory down), one per origin URL. Each path is resolved
against the clone's ORIGIN default branch (origin/HEAD, else origin/main, else
origin/master) with `git ls-tree`: what the URL serves, not whatever is checked
out. This never fetches; the report prints each repo's origin-branch commit
date so a reader can judge how fresh the comparison was.

REPORTS ONLY — never edits.

Verdicts
--------
  ok          present on the origin default branch
  renamed     CONFIRMED — absent, and the repo's history renamed it; `forward_to`
              is where it lives now (rename chains followed). Git history is the
              forwarding table, so nobody has to keep one by hand. A hop whose
              history kind is `moved` is inferred, not paired by git: one commit
              deleted the path and added a file of the same name elsewhere. Such
              a finding carries `inferred: true` — compare the two files before
              repointing, since a common name (README.md, SKILL.md) can pair an
              unrelated delete and add
  deleted     CONFIRMED — absent, and the repo's history deleted it (commit cited)
  unknown     LEAD — absent and never in this clone's history, beside tracked
              content (its directory exists, or it is a URL): a typo, or a file
              newer than this clone's last fetch
  unanchored  a bare path absent with no history that reads as runtime layout —
              its directory is absent too, it is a data file (.jsonl, .log, ...),
              or it is a directory none of whose files ever existed here (not a
              finding). A directory whose files DID exist resolves like a file:
              renamed under one new prefix (forwarded), or deleted
  ambiguous   a bare path with a shared first segment, absent everywhere with no
              history: it may belong to a repo not cloned here (not a finding)
  branch_url  LEAD — a URL pinned to a branch other than the default. It dies
              when the branch is deleted after merge; `forward_to` is the
              default-branch URL when the path exists there
  pinned      a URL pinned to a tag or a commit: immutable, not checked
  ignored     absent from the branch but matched by the repo's .gitignore: a
              runtime or generated path (a log, a state dir), so absence from
              git says nothing about it (not a finding)
  unresolved  no local clone of the URL's repo (not a finding)
  exempt      marked deliberately historical with `ref-drift-exempt`, the marker
              tree-code-ref-drift.py honors (same line or the few above it)

Only `renamed` and `deleted` count toward confirmed_total. Both rest on positive
evidence in the repo's own history, so a clone that is merely behind cannot
manufacture one; the exception is a file deleted, then restored upstream after
this clone's last fetch.

THE ZERO MUST BE INTERPRETABLE (guard-1641). `positive_control.verified_present`
counts references resolved to a clone AND found present. When it is 0 the
instrument matched nothing, and the report says so instead of printing a
clean-looking zero. `positive_control.history_unread` lists the repos whose
history (`git log`) could not be read: a missing path there cannot be graded
renamed or deleted, so it falls to a lead or unanchored, and the report is
marked uninterpretable instead of counting a zero those repos never earned.

Usage
-----
  py -3 core/scripts/tree-repo-path-check.py                  # human report
  py -3 core/scripts/tree-repo-path-check.py --output json
  py -3 core/scripts/tree-repo-path-check.py --cites <path>   # who cites this?

Run `--cites <repo-relative path>` BEFORE renaming or deleting a file that tree
nodes may cite: it lists every node whose reference resolves to that path (or
to any path under it, for a directory), with the repo it resolved in.
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _paths import AGENTS_PARENT_DIR, PROJECT_ROOT, resolve_file_path  # noqa: E402

# Repo roots and the exempt marker come from the sibling scanner, so the two
# never disagree about which repos exist or what `ref-drift-exempt` means.
_spec = importlib.util.spec_from_file_location(
    "tree_code_ref_drift", str(SCRIPT_DIR / "tree-code-ref-drift.py"))
_drift = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_drift)

URL_RE = re.compile(r"https?://github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?:blob|tree)/"
                    r"(?P<rest>[^\s)>\]`'\"#?<]+)")
# A path-shaped token of 2+ segments. The lookbehind keeps it from starting
# inside a URL, a longer path, or an absolute `C:/...` path.
BARE_RE = re.compile(r"(?<![\w/.:@-])/?(?P<path>[\w.@+-]+(?:/[\w.@+-]+)+/?)")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
# A real extension: lowercase, led by a letter. Rejects the dotted symbol names
# that look like paths (`episode.run_episode`, `Handler.Place`, `aspiration/1.0`).
EXT_RE = re.compile(r"^[a-z][a-z0-9]{0,7}$")
DATA_EXTS = {"jsonl", "log", "db", "sqlite", "csv", "parquet"}
TRAILING = ".,;:"
PLACEHOLDERS = ("...", "\u2026")
VIRTUAL_PREFIXES = {"world", "meta", AGENTS_PARENT_DIR}
CONFIRMED = {"renamed", "deleted"}
LEADS = {"unknown", "branch_url"}


def _git(cwd, *args):
    """stdout of a git command, or None when it fails. Fail-open per repo: one
    broken clone costs its own references, never the scan."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), "-c", "core.quotePath=false", *args],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def origin_key(url):
    m = re.search(r"[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", (url or "").strip())
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def discover_clones(roots):
    """{'owner/repo': clone_dir}, one per origin URL. A primary checkout (a
    `.git` directory) is preferred over a worktree (a `.git` file) of the same
    repo, so a short-lived worktree never stands in for its repo."""
    clones = {}
    for root in roots:
        try:
            candidates = [root] + sorted(p for p in root.iterdir() if p.is_dir())
        except OSError:
            continue
        for d in candidates:
            dot = d / ".git"
            if not dot.exists():
                continue
            key = origin_key(_git(d, "config", "--get", "remote.origin.url"))
            if key and (key not in clones or (dot.is_dir() and not (clones[key] / ".git").is_dir())):
                clones[key] = d
    return clones


class Repo:
    """One clone, read lazily: nothing runs git until a reference needs it."""

    def __init__(self, key, clone):
        self.key, self.clone = key, Path(clone)
        self._branch = False
        self._files = self._dirs = self._events = None
        self.history_ok = None  # None: never needed; False: the history read failed

    def branch(self):
        """(ref, short name, head sha, head date) of the origin default branch, or None."""
        if self._branch is False:
            self._branch = None
            for ref in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main",
                        "refs/remotes/origin/master"):
                head = _git(self.clone, "log", "-1", "--format=%h %cs", ref)
                if head:
                    name = (_git(self.clone, "rev-parse", "--abbrev-ref", ref) or "").strip()
                    self._branch = (ref, name.split("/", 1)[-1], *head.split())
                    break
        return self._branch

    def files(self):
        if self._files is None:
            b = self.branch()
            out = _git(self.clone, "ls-tree", "-r", "--name-only", "-z", b[0]) if b else None
            self._files = set(filter(None, (out or "").split("\0")))
            self._dirs = {f.rsplit("/", i)[0] for f in self._files for i in range(1, f.count("/") + 1)}
        return self._files

    def events(self):
        """{old path: (kind, new path, commit, date, subject)} — the NEWEST rename,
        move or delete of each path on the default branch. One full-history log
        per repo, because git pairs a rename only when BOTH sides are in the
        pathspec: a per-path log reports every rename as a plain delete."""
        if self._events is None:
            self._events = {}
            out = _git(self.clone, "log", self.branch()[0], "--diff-filter=ADR", "-M",
                       "--name-status", "--format=%x01%h%x02%cs%x02%s")
            # A failed read is not an empty history: every missing path would fall
            # to a lead with nothing in the report saying why.
            self.history_ok = out is not None
            for block in (out or "").split("\x01")[1:]:
                head, _, body = block.partition("\n")
                cur = tuple(head.split("\x02", 2))
                if len(cur) != 3:
                    continue
                added, deleted = {}, []
                for line in body.splitlines():
                    parts = line.split("\t")
                    if parts[0].startswith("R") and len(parts) == 3:
                        self._events.setdefault(parts[1], ("renamed", parts[2], *cur))
                    elif parts[0] == "A" and len(parts) == 2:
                        added.setdefault(parts[1].rsplit("/", 1)[-1], []).append(parts[1])
                    elif parts[0] == "D" and len(parts) == 2:
                        deleted.append(parts[1])
                # A delete plus an add of the same file name in one commit is a move
                # git left unpaired (edited past its 50% similarity bar). Kind
                # `moved` keeps the inference visible next to git's own `renamed`.
                for old in deleted:
                    same = added.get(old.rsplit("/", 1)[-1], [])
                    self._events.setdefault(old, ("moved", same[0], *cur) if len(same) == 1
                                            else ("deleted", None, *cur))
        return self._events

    def resolve(self, path):
        """(verdict, detail) for a repo-relative path on the origin default branch."""
        files, p = self.files(), path.strip("/")
        if p in files or p in self._dirs:
            return "ok", {}
        # rc 0 = ignored. A log or state dir untracked by a past commit reads as
        # "deleted" in history while it still exists at runtime on every box.
        if _git(self.clone, "check-ignore", "-q", "--no-index", "--", p) is not None:
            return "ignored", {}
        if path.endswith("/"):
            return self._resolve_dir(p)
        now, chain = self._follow(p)
        if now:
            inferred = {"inferred": True} if any(h["kind"] == "moved" for h in chain) else {}
            return "renamed", {"forward_to": now, "history": chain, **inferred}
        if chain:  # deleted, or a rename trail that went cold: positive evidence of removal
            return "deleted", {"history": chain}
        # Absent with no history is a lead only beside tracked content. A data
        # file, or a path whose directory does not exist here, is usually
        # runtime or server layout that shares a top-level name with the repo.
        parent = p.rsplit("/", 1)[0] if "/" in p else ""
        if p.rsplit(".", 1)[-1] in DATA_EXTS or (parent and parent not in self._dirs):
            return "unanchored", {}
        return "unknown", {}

    def _follow(self, p):
        """(where p lives now or None, the rename/delete chain that got it there)."""
        files, events, chain = self.files(), self.events(), []
        while p in events and len(chain) < 20 and p not in (c["path"] for c in chain):
            kind, new, sha, date, subject = events[p]
            chain.append({"path": p, "kind": kind, "commit": sha, "date": date, "subject": subject[:120]})
            if kind == "deleted":
                return None, chain
            p = new
            if p in files:
                return p, chain
        return None, chain

    def _resolve_dir(self, p):
        """Git tracks no directories, so an absent one is judged by the history
        of the files that were under it. When at least half of them live on under
        one new prefix (following every rename hop), the directory moved there;
        otherwise it was removed. No file history at all is no evidence either way."""
        under = [old for old in self.events() if old.startswith(p + "/")]
        if not under:
            return "unanchored", {}
        prefixes, first_hops, inferred = {}, [], set()
        for old in under:
            now, chain = self._follow(old)
            first_hops.append(chain[0])
            if now:
                suffix = old[len(p):]
                prefix = now[:-len(suffix)] if now.endswith(suffix) else now.rsplit("/", 1)[0]
                prefixes[prefix] = prefixes.get(prefix, 0) + 1
                if any(h["kind"] == "moved" for h in chain):
                    inferred.add(prefix)
        newest = max(first_hops, key=lambda hop: hop["date"])
        history = [dict(newest, path=p + "/")]
        if prefixes:
            prefix, n = max(prefixes.items(), key=lambda item: item[1])
            if n * 2 >= len(under) and prefix in self._dirs:
                return "renamed", {"forward_to": prefix + "/", "moved": f"{n}/{len(under)}",
                                   "history": history,
                                   **({"inferred": True} if prefix in inferred else {})}
        return "deleted", {"history": history}


def classify_url(repo, owner, name, rest):
    """(verdict, path, detail) for the part of a blob/tree URL after `/blob/`."""
    segs = rest.split("/")
    b = repo.branch()
    if not b:
        return "unresolved", "/".join(segs[1:]), {"why": "clone has no origin default branch"}
    if SHA_RE.match(segs[0]):
        return "pinned", "/".join(segs[1:]), {"ref": segs[0]}
    if segs[0] == b[1]:
        path = "/".join(segs[1:])
        verdict, detail = repo.resolve(path) if path else ("ok", {})
        # A URL names its repo exactly, so a missing path there is a broken
        # link whatever its directory: the parent-anchor rule is for bare paths.
        return ("unknown" if verdict == "unanchored" else verdict), path, detail
    if _git(repo.clone, "rev-parse", "--verify", "--quiet", f"refs/tags/{segs[0]}") is not None:
        return "pinned", "/".join(segs[1:]), {"ref": segs[0]}
    # A branch name may itself contain '/', so try every split for a path that
    # exists on the default branch — the URL the reference should carry instead.
    for i in range(1, len(segs)):
        path = "/".join(segs[i:])
        if path and repo.resolve(path)[0] == "ok":
            return "branch_url", path, {
                "ref": "/".join(segs[:i]),
                "forward_to": f"https://github.com/{owner}/{name}/blob/{b[1]}/{path}"}
    return "branch_url", "/".join(segs[1:]), {"ref": segs[0]}


def classify_bare(repos, owners, path):
    """(verdict, repo key, detail) for a bare path, trying every clone that owns
    its first segment, this Mind's first. Any `ok` wins. A sole owner's verdict
    stands; for a shared first segment (`docs/`, `core/`) only history-backed
    verdicts do, since "absent here" may just mean "another repo's path"."""
    results = []
    for k in owners:
        if not repos[k].branch():
            continue
        verdict, detail = repos[k].resolve(path)
        if verdict == "ok":
            return verdict, k, detail
        results.append((verdict, k, detail))
    if not results:
        return "unresolved", owners[0], {}
    verdict, k, detail = results[0]
    if len(owners) > 1 and verdict in ("unknown", "unanchored"):
        # Absent with no history in the first owner says only that the path is
        # not THAT repo's; a rename or delete recorded in another owner is the
        # history-backed verdict the docstring says counts.
        return next((r for r in results[1:] if r[0] in CONFIRMED), ("ambiguous", k, {}))
    return verdict, k, detail


def tree_l1(nodes):
    """The live set of tree L1 directories, derived from node files (never a
    hardcoded taxonomy) — same derivation as tree.py's dangling-ref iterator."""
    l1 = set()
    for node in nodes.values():
        f = node.get("file") or ""
        if f.startswith("world/knowledge/tree/"):
            f = f[len("world/knowledge/tree/"):]
        elif f.startswith(("world/", "meta/")):
            continue
        seg = f.split("/", 1)[0]
        if seg:
            l1.add(seg[:-3] if seg.endswith(".md") else seg)
    return l1


def iter_bodies(nodes, stats):
    """(node key, body) for every node, through `_tree.yaml`'s own file field
    (guard-4692: never a glob — regroups leave ghost duplicates)."""
    for key, node in sorted(nodes.items()):
        if not node.get("file"):
            continue
        try:
            body = Path(resolve_file_path(node["file"])).read_text(encoding="utf-8", errors="replace")
        except OSError:
            stats["unreadable_nodes"] += 1
            continue
        stats["nodes_scanned"] += 1
        yield key, body


def scan(bodies, clones, home_key, l1, stats, cites=None):
    """Classify every reference. Returns (findings, citing); `citing` lists the
    references resolving to `cites` (or under it) when that is given."""
    repos = {k: Repo(k, c) for k, c in clones.items()}
    top = {}

    def owners_of(first):
        """Clones with `first` as a top-level entry, this Mind's first. Read from
        the checkout (one listdir per clone) — attribution only; every verdict
        comes from the origin branch."""
        if not top:
            for k, r in repos.items():
                try:
                    top[k] = {e for e in os.listdir(r.clone) if e != ".git"}
                except OSError:
                    top[k] = set()
        return sorted((k for k, entries in top.items() if first in entries),
                      key=lambda k: (k != home_key, k))

    findings, citing = [], []
    want = cites.strip("/") if cites else None
    for key, body in bodies:
        refs = []
        for m in URL_RE.finditer(body):
            rest = m["rest"].rstrip(TRAILING)
            refs.append((m.start(), "url", f"{m['owner']}/{m['repo']}".lower(), rest,
                         m.group(0).rstrip(TRAILING), (m["owner"], m["repo"])))
        for m in BARE_RE.finditer(body):
            # Placeholders are tested BEFORE the trailing-dot trim, which would
            # otherwise turn `/c/...` into the directory reference `c/` — and on
            # the text just past the match, where a `…` (not a path char) lands.
            after = body[m.end():m.end() + 3]
            if any(p in m["path"] or after.startswith(p) for p in PLACEHOLDERS):
                continue
            path = m["path"].rstrip(TRAILING)
            segs = path.rstrip("/").split("/")
            stem, dot, ext = segs[-1].rpartition(".")
            if not (path.endswith("/") or (dot and (not stem or EXT_RE.match(ext)))):
                continue  # no real extension: prose or a symbol far more often than a path
            # A one-letter first segment is a shell drive path (`/c/Users/...`).
            if (len(segs[0]) == 1 or segs[0] in l1 or segs[0] in VIRTUAL_PREFIXES
                    or {".", ".."} & set(segs)):
                continue
            owners = owners_of(segs[0])
            if owners:
                refs.append((m.start(), "bare", owners, path, path, None))
        # One verdict per distinct reference, read from its first occurrence NOT
        # marked exempt: an exempt history mention must not hide a later mention
        # presenting the same path as current. Exempt only when every occurrence
        # is (the drift scanner checks per occurrence for the same reason).
        occurrences = {}
        for ref in refs:
            occurrences.setdefault((ref[1], ref[4]), []).append(ref)
        for same in occurrences.values():
            stats["refs_total"] += 1
            live = next((r for r in same if not _drift._is_exempt(body, r[0])), None)
            if live is None:
                stats["exempt"] += 1
                continue
            _, form, rkey, target, raw, url_parts = live
            if form == "bare":
                path = target
                verdict, rkey, detail = classify_bare(repos, rkey, path)
            elif rkey not in repos:
                stats["unresolved"] += 1
                continue
            else:
                verdict, path, detail = classify_url(repos[rkey], *url_parts, target)
            stats[verdict] += 1
            if want and (path.strip("/") == want or path.strip("/").startswith(want + "/")):
                citing.append({"node": key, "repo": rkey, "ref": raw, "verdict": verdict})
            if verdict in CONFIRMED or verdict in LEADS:
                findings.append({"verdict": verdict,
                                 "confidence": "confirmed" if verdict in CONFIRMED else "lead",
                                 "node": key, "form": form, "repo": rkey, "ref": raw,
                                 "path": path, **detail})
    findings.sort(key=lambda f: (f["confidence"] != "confirmed", f["node"], f["ref"]))
    used = {f["repo"] for f in findings} | {c["repo"] for c in citing}
    repo_info = {k: {"clone": str(r.clone), "branch": r.branch()[1], "head": r.branch()[2],
                     "head_date": r.branch()[3], "history_read": r.history_ok}
                 for k, r in repos.items()
                 if (k in used or r.history_ok is False) and r.branch()}
    return findings, citing, repo_info


def positive_control(stats, repo_info):
    """guard-1641: a zero is a clean bill only when something resolved AND every
    repo whose history a missing path needed was actually read."""
    unread = sorted(k for k, info in repo_info.items() if info.get("history_read") is False)
    if not stats["ok"]:
        why = ("ZERO references resolved and verified — a finding count of 0 says nothing "
               "about the corpus, only that the instrument matched nothing")
    elif unread:
        why = (f"history (git log) could not be read in {len(unread)} repo(s): a missing path "
               "there cannot be graded renamed or deleted, so confirmed_total says nothing "
               "about them")
    else:
        why = ("references resolved to a clone and were found present, so a low finding "
               "count reflects the corpus")
    return {"verified_present": stats["ok"], "history_unread": unread,
            "interpretable": stats["ok"] > 0 and not unread, "why": why}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo-root", action="append", default=[],
                    help="Repeatable. Defaults to PROJECT_ROOT + AGENT_WRITE_PATH.")
    ap.add_argument("--output", choices=["human", "json"], default="human")
    ap.add_argument("--cites", metavar="PATH",
                    help="List the nodes citing this repo-relative path (or a path under it).")
    ap.add_argument("--limit", type=int, default=40, help="Findings shown in human output.")
    args = ap.parse_args()

    import tree as _tree  # deferred: the tree loader is only needed for a live scan
    nodes = _tree.read_tree().get("nodes", {})
    roots = [Path(r) for r in args.repo_root] if args.repo_root else _drift.default_repo_roots()
    clones = discover_clones([r for r in roots if r.is_dir()])
    home_key = origin_key(_git(PROJECT_ROOT, "config", "--get", "remote.origin.url"))
    stats = {k: 0 for k in ("nodes_scanned", "unreadable_nodes", "refs_total", "exempt", "ok",
                            "renamed", "deleted", "unknown", "branch_url", "pinned", "ignored",
                            "unanchored", "ambiguous", "unresolved")}
    findings, citing, repo_info = scan(iter_bodies(nodes, stats), clones, home_key,
                                       tree_l1(nodes), stats, args.cites)
    confirmed = stats["renamed"] + stats["deleted"]
    control = positive_control(stats, repo_info)
    report = {"clones_found": len(clones), "repos": repo_info, "stats": stats,
              "confirmed_total": confirmed, "lead_total": stats["unknown"] + stats["branch_url"],
              "positive_control": control, "findings": findings}
    if args.cites:
        report = {"cites": args.cites, "citing_total": len(citing), "citing": citing,
                  "clones_found": len(clones), "repos": repo_info}

    if args.output == "json":
        print(json.dumps(report, indent=2))
        return 0
    if args.cites:
        print(f"[tree-repo-path-check] {len(citing)} reference(s) to {args.cites}")
        for c in citing:
            print(f"  {c['node']}: {c['ref']}  ({c['repo']}, {c['verdict']})")
        return 0
    print(f"[tree-repo-path-check] clones={len(clones)} nodes={stats['nodes_scanned']} "
          f"refs={stats['refs_total']} ok={stats['ok']} confirmed={confirmed} "
          f"leads={report['lead_total']} pinned={stats['pinned']} ignored={stats['ignored']} "
          f"unresolved={stats['unresolved']} exempt={stats['exempt']}")
    print(f"  positive control: {control['why']}"
          + ("" if control["interpretable"] else "  [UNINTERPRETABLE]"))
    if control["history_unread"]:
        print(f"  history unread: {', '.join(control['history_unread'])}")
    for k, info in sorted(repo_info.items()):
        print(f"  {k}: origin/{info['branch']} @ {info['head']} ({info['head_date']})")
    for f in findings[:args.limit]:
        extra = f" -> {f['forward_to']}" if f.get("forward_to") else ""
        if f.get("inferred"):
            extra += " (INFERRED move: compare content before repointing)"
        if f.get("history"):
            h = f["history"][-1]
            extra += f"  [{h['kind']} in {h['commit']} {h['date']}: {h['subject']}]"
        print(f"  {f['confidence'].upper():9} {f['verdict']:10} {f['node']}: {f['ref']}{extra}")
    if len(findings) > args.limit:
        print(f"  ... {len(findings) - args.limit} more (use --output json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
