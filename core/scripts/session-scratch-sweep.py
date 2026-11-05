#!/usr/bin/env python3
"""session-scratch-sweep.py - list, archive and reclaim stale iteration scratch
under agents/<agent>/sessions/<SID>/scratch (g-115-13702).

Per-session scratch is the sanctioned home for iteration working files
(.claude/rules/no-scratchpad.md) and nothing else reclaims it by age while its
session lives: housekeeping-tick Lane B sweeps the harness scratchpad, a
different tree. One live session's scratch reached 25 GiB on a disk shared by
31 containers.

  session-scratch-sweep.py                            DRY RUN: list, change nothing
  session-scratch-sweep.py --archive-to DIR --apply   archive, verify, then delete

DRY RUN IS THE DEFAULT (guard-5494, guard-1301). --apply is the only flag that
changes anything. Each top-level scratch entry gets exactly one verdict, the
first that holds:

  keep-symlink / keep-pinned / keep-unreadable   never followed / --keep NAME /
                                                 a subtree could not be read
  keep-young       newest mtime-or-ctime in the tree is inside --min-age-days
                   (ctime too: `cp -a` and `tar x` keep old mtimes on new copies)
  keep-live        a running process has its cwd, an open file or an argv path
                   inside the entry (/proc scan; no pgrep)
  archive-then-delete   old, and the entry is NAMED in a durable store, or holds
                   a git checkout with uncommitted/unpushed work, or the
                   citation scan could not be verified (fail closed)
  keep-cited-no-archive  the same, with no usable --archive-to: nothing is deleted
  delete           old, uncited, not held, no unsaved git work

Archive-before-delete (.claude/rules/archive-before-delete.md): an archived entry
is COPIED (never moved) into <archive-to>/<run>/<session>/<name>, every file is
read back and its sha256, count and bytes compared with the source, and the
source is removed only if it still equals what was enumerated. The archive must
sit on a different device than the scratch (--allow-same-device is for tests).
Uncited entries are deleted after their name, bytes, file count and mtimes are in
manifest.jsonl. RECEIPT.md sits at the top of the run directory. Without
--archive-to the run directory is core/logs/session-scratch-sweep/ (box-local).

Not covered: the LIVE session's current iteration directories stay because they
are young. A process that holds nothing open but reads a path later is invisible.
Only this agent's sessions are touched (--agent), never another agent's.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

DEFAULT_MIN_AGE_DAYS = 7.0
SNAPSHOT_PY_MIN = 50       # .py files directly inside a core/scripts dir => framework snapshot
KIND_DEPTH = 5             # how far below an entry kind/git detection looks
GIT_ROOT_CAP = 5           # git checkouts examined per entry
COPY_CHUNK = 4 * 1024 * 1024
TEXT_EXTS = {".md", ".jsonl", ".json", ".yaml", ".yml", ".txt", ".out", ".tsv", ".csv"}
MAX_TEXT_BYTES = 512 * 1024 * 1024
WORLD_SKIP_TOP = {".history", ".git", "body-staged-wm", "telemetry"}
AGENT_SKIP_DIRS = {"sessions", "temp", "session", ".history", ".git", "node_modules"}
PLAIN_WORLD = {"aspirations.jsonl", "aspirations-archive.jsonl",
               "reasoning-bank.jsonl", "guardrails.jsonl"}
PLAIN_AGENT = {"aspirations.jsonl", "experience.jsonl", "experience-archive.jsonl",
               "journal.jsonl"}
PLAIN_AGENT_DIRS = {"experience", "journal"}
TOKEN_RE = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.\-]*[A-Za-z0-9_])?")
GOAL_ID = "g-115-13702"
GIB = 1024 ** 3
MIB = 1024 ** 2


def utc_stamp(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t if t is not None else time.time()))


# -- enumeration --------------------------------------------------------------

def discover(sessions_root: Path, sids: list[str] | None = None) -> list[tuple[str, str]]:
    """[(session, scratch_dir)] for each session dir that has a real scratch dir."""
    out: list[tuple[str, str]] = []
    if not sessions_root.is_dir():
        return out
    for sd in sorted(sessions_root.iterdir()):
        sc = sd / "scratch"
        if not sd.is_dir() or sd.is_symlink() or sc.is_symlink() or not sc.is_dir():
            continue
        if sids and sd.name not in sids:
            continue
        out.append((sd.name, str(sc)))
    return out


def walk_entry(path: str) -> dict:
    """Stats of one top-level scratch entry. Never follows symlinks."""
    st = os.lstat(path)
    w = {"files": 0, "dirs": 0, "other": 0, "bytes": 0, "disk_bytes": 0, "unreadable": 0,
         "newest": max(st.st_mtime, st.st_ctime), "newest_mtime": st.st_mtime,
         "git_roots": [], "core_scripts_py": 0}
    if stat.S_ISLNK(st.st_mode):
        w["other"] = 1
        return w
    if not stat.S_ISDIR(st.st_mode):
        if stat.S_ISREG(st.st_mode):
            w["files"], w["bytes"], w["disk_bytes"] = 1, st.st_size, st.st_blocks * 512
        else:
            w["other"] = 1
        return w
    w["dirs"] = 1
    seen: set = set()
    stack = [(path, 0)]
    while stack:
        d, depth = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            w["unreadable"] += 1
            continue
        py_here = 0
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    w["unreadable"] += 1
                    continue
                w["newest"] = max(w["newest"], s.st_mtime, s.st_ctime)
                w["newest_mtime"] = max(w["newest_mtime"], s.st_mtime)
                if (e.name == ".git" and depth < KIND_DEPTH
                        and len(w["git_roots"]) < GIT_ROOT_CAP):
                    w["git_roots"].append(os.path.relpath(d, path))
                m = s.st_mode
                if stat.S_ISDIR(m):
                    w["dirs"] += 1
                    stack.append((e.path, depth + 1))
                elif stat.S_ISREG(m):
                    w["files"] += 1
                    w["bytes"] += s.st_size
                    if s.st_nlink > 1:
                        key = (s.st_dev, s.st_ino)
                        if key in seen:
                            continue
                        seen.add(key)
                    w["disk_bytes"] += s.st_blocks * 512
                    if e.name.endswith(".py"):
                        py_here += 1
                else:
                    w["other"] += 1
        if py_here >= SNAPSHOT_PY_MIN and d.replace(os.sep, "/").endswith("/core/scripts"):
            w["core_scripts_py"] = max(w["core_scripts_py"], py_here)
    return w


def kind_of(path: str, w: dict) -> str:
    if os.path.islink(path):
        return "symlink"
    if not os.path.isdir(path):
        return "file"
    if w["core_scripts_py"]:
        return "snapshot-root"
    if w["git_roots"]:
        return "git-checkout"
    return "iteration-dir"


def enumerate_entries(roots: list[tuple[str, str]]) -> list[dict]:
    rows: list[dict] = []
    for session, scratch in roots:
        try:
            names = sorted(os.listdir(scratch))
        except OSError:
            continue
        for name in names:
            p = os.path.join(scratch, name)
            try:
                w = walk_entry(p)
            except OSError:
                continue
            w.update({"session": session, "scratch": scratch, "name": name, "path": p,
                      "kind": kind_of(p, w)})
            rows.append(w)
    return rows


# -- evidence: citations, live holders, git work ------------------------------

def corpus_plan(world_dir: Path | None, agents_dir: Path | None) -> list[tuple[Path, str, str]]:
    """[(file, mode, label)]. mode 'plain' = any token hit counts (narrative stores);
    'loose' = a token counts only on a line that also says 'scratch'."""
    plan: list[tuple[Path, str, str]] = []

    def add(path: Path, mode: str, label: str) -> None:
        if path.suffix.lower() in TEXT_EXTS:
            plan.append((path, mode, label))

    if world_dir and world_dir.is_dir():
        for root, dirs, files in os.walk(world_dir):
            rel = os.path.relpath(root, world_dir)
            dirs[:] = [d for d in dirs if d not in (".history", ".git")
                       and not (rel == "." and d in WORLD_SKIP_TOP)]
            for fn in sorted(files):
                p = Path(root) / fn
                mode = "plain" if (rel == "." and fn in PLAIN_WORLD) else "loose"
                add(p, mode, "world/" + (fn if rel == "." else os.path.join(rel, fn)))
    if agents_dir and agents_dir.is_dir():
        for adir in sorted(agents_dir.iterdir()):
            if not adir.is_dir():
                continue
            for root, dirs, files in os.walk(adir):
                dirs[:] = [d for d in dirs if d not in AGENT_SKIP_DIRS]
                parent = os.path.basename(root)
                for fn in sorted(files):
                    mode = "plain" if (fn in PLAIN_AGENT or parent in PLAIN_AGENT_DIRS) else "loose"
                    add(Path(root) / fn, mode, "agents/" + os.path.relpath(Path(root) / fn, agents_dir))
            # live state that can still point at a scratch dir: the cross-session dir's files and each
            # session dir's own top-level files (working memory, binding) - never the scratch trees
            live_dirs = [adir / "session"]
            if (adir / "sessions").is_dir():
                live_dirs += [sd for sd in sorted((adir / "sessions").iterdir()) if sd.is_dir()]
            for ld in live_dirs:
                if ld.is_dir():
                    for f in sorted(ld.iterdir()):
                        if f.is_file():
                            add(f, "loose", "agents/" + os.path.relpath(f, agents_dir))
    return plan


def _has_scratch(line: str) -> bool:
    return "scratch" in line or "Scratch" in line or "SCRATCH" in line


def scan_citations(names: set, plan: list, control: str | None = None) -> tuple[dict, dict]:
    """{name: {'hits': n, 'sources': [labels]}}, stats. A name counts as cited when it
    appears as a whole token (path segments split) in a corpus file under the file's mode."""
    wanted = {n for n in names if TOKEN_RE.fullmatch(n)}
    odd = sorted(n for n in names if n not in wanted)
    if control:
        wanted.add(control)
    cited: dict = {}
    stats = {"files": 0, "bytes": 0, "unreadable": 0, "control": control, "control_ok": None}

    def record(tok: str, label: str) -> None:
        d = cited.setdefault(tok, {"hits": 0, "sources": []})
        d["hits"] += 1
        if label not in d["sources"] and len(d["sources"]) < 5:
            d["sources"].append(label)

    for path, mode, label in plan:
        try:
            size = path.stat().st_size
            if size > MAX_TEXT_BYTES:
                stats["unreadable"] += 1
                continue
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if mode == "loose" and not _has_scratch(line):
                        continue
                    for tok in wanted.intersection(TOKEN_RE.findall(line)):
                        record(tok, label)
                    for n in odd:
                        if n in line:
                            record(n, label)
            stats["files"] += 1
            stats["bytes"] += size
        except OSError:
            stats["unreadable"] += 1
    if control:
        stats["control_ok"] = control in cited
        if control not in names:
            cited.pop(control, None)
    return cited, stats


def world_control(world_dir: Path | None) -> str | None:
    """The id of the first record of the world aspirations store: a token the scan
    MUST find, which proves the primary store was read and tokenized."""
    if not world_dir:
        return None
    try:
        with open(Path(world_dir) / "aspirations.jsonl", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    v = json.loads(line).get("id")
                    return v if isinstance(v, str) and TOKEN_RE.fullmatch(v) else None
    except (OSError, ValueError, AttributeError):
        return None
    return None


def live_holders(roots: list[tuple[str, str]]) -> tuple[dict, dict]:
    """{(session, entry): [pids]} for processes whose cwd, open fd or argv path is
    inside a scratch root. {'available': False} when /proc cannot be read."""
    prefixes: dict = {}
    for s, sc in roots:             # /proc reports resolved paths; argv may carry the unresolved spelling
        prefixes[os.path.realpath(sc).rstrip("/") + "/"] = s
        prefixes[os.path.abspath(sc).rstrip("/") + "/"] = s
    stats = {"available": False, "scanned": 0, "unreadable": 0}
    holders: dict = {}
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return holders, stats
    me = os.getpid()
    for pid in pids:
        if int(pid) == me:
            continue
        base = "/proc/" + pid
        targets: list[str] = []
        try:
            targets.append(os.readlink(base + "/cwd"))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            stats["unreadable"] += 1
            continue
        try:
            for fd in os.listdir(base + "/fd"):
                try:
                    targets.append(os.readlink(base + "/fd/" + fd))
                except OSError:
                    pass
        except OSError:
            stats["unreadable"] += 1
        try:
            with open(base + "/cmdline", "rb") as fh:
                targets += [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        except OSError:
            pass
        stats["scanned"] += 1
        for t in targets:
            if t.endswith(" (deleted)"):
                t = t[:-10]
            for prefix, session in prefixes.items():
                if t.startswith(prefix):
                    entry = t[len(prefix):].split("/", 1)[0]
                    if entry:
                        holders.setdefault((session, entry), set()).add(int(pid))
    stats["available"] = stats["scanned"] > 0
    return {k: sorted(v) for k, v in holders.items()}, stats


def git_risk(repo_dir: str, timeout: int = 60) -> str | None:
    """None when the checkout is clean and every local commit is on a remote ref;
    otherwise the reason. Read-only (GIT_OPTIONAL_LOCKS=0)."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")

    def run(args: list[str]):
        return subprocess.run(["git", "-C", repo_dir] + args, capture_output=True,
                              text=True, timeout=timeout, env=env)
    try:
        st = run(["status", "--porcelain"])
        if st.returncode != 0:
            return "git-status-failed"
        if st.stdout.strip():
            return "uncommitted-changes"
        lg = run(["log", "--branches", "--not", "--remotes", "--oneline", "-n", "1"])
        if lg.returncode != 0:
            return "git-log-failed"
        if lg.stdout.strip():
            return "unpushed-commits"
    except (OSError, subprocess.TimeoutExpired):
        return "git-unavailable"
    return None


# -- verdicts -----------------------------------------------------------------

def annotate(entries: list[dict], *, now: float, min_age_days: float, keep: set,
             archive_ok: bool, cited: dict, cited_ok: bool, holders: dict, live_ok: bool,
             git_check=git_risk) -> None:
    cutoff = now - min_age_days * 86400
    for e in entries:
        e["age_days"] = round((now - e["newest"]) / 86400, 1)
        e["cited_by"] = []
        e["held_by"] = holders.get((e["session"], e["name"]), [])
        e["git_risk"] = None
        if e["kind"] == "symlink":
            e["verdict"], e["reason"] = "keep-symlink", "top-level symlink is never followed"
        elif e["name"] in keep:
            e["verdict"], e["reason"] = "keep-pinned", "named by --keep"
        elif e["unreadable"]:
            e["verdict"], e["reason"] = "keep-unreadable", "%d unreadable path(s)" % e["unreadable"]
        elif e["newest"] >= cutoff:
            e["verdict"], e["reason"] = "keep-young", "touched %.1f d ago" % e["age_days"]
        elif e["held_by"]:
            e["verdict"], e["reason"] = "keep-live", "held by pid %s" % e["held_by"]
        else:
            c = cited.get(e["name"])
            why = []
            if c:
                e["cited_by"] = c["sources"]
                why.append("named %d time(s) in %s" % (c["hits"], ", ".join(c["sources"][:3])))
            if not cited_ok:
                why.append("citation scan not verified")
            if not live_ok:
                why.append("live-process scan unavailable")
            if e["git_roots"] and git_check is not None:
                for gr in e["git_roots"]:
                    risk = git_check(os.path.normpath(os.path.join(e["path"], gr)))
                    if risk:
                        e["git_risk"] = risk
                        why.append("git checkout '%s': %s" % (gr, risk))
                        break
            if why:
                e["verdict"] = "archive-then-delete" if archive_ok else "keep-cited-no-archive"
                e["reason"] = "; ".join(why)
            else:
                e["verdict"], e["reason"] = "delete", "uncited, idle %.1f d" % e["age_days"]


def totals(entries: list[dict]) -> dict:
    t: dict = {}
    for e in entries:
        r = t.setdefault(e["verdict"], {"entries": 0, "files": 0, "bytes": 0, "disk_bytes": 0})
        r["entries"] += 1
        r["files"] += e["files"]
        r["bytes"] += e["bytes"]
        r["disk_bytes"] += e["disk_bytes"]
    return t


# -- archive / delete ---------------------------------------------------------

def sha_file(path: str, drop_cache: bool = False) -> str:
    """sha256 of a file. drop_cache evicts its pages first so the read comes from the
    device, not from the cache the copy just filled (a read-back worth the name)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        if drop_cache and hasattr(os, "posix_fadvise"):
            try:
                os.posix_fadvise(fh.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except OSError:
                pass
        for chunk in iter(lambda: fh.read(COPY_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_hash(src: str, dst: str) -> tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        for chunk in iter(lambda: fi.read(COPY_CHUNK), b""):
            h.update(chunk)
            fo.write(chunk)
            n += len(chunk)
    try:
        os.utime(dst, ns=(os.stat(src).st_atime_ns, os.stat(src).st_mtime_ns))
        os.chmod(dst, stat.S_IMODE(os.stat(src).st_mode))
    except OSError:
        pass
    return h.hexdigest(), n


def copy_tree(src: str, dst: str) -> dict:
    """Copy src to dst. Returns {'files': {rel: (sha, size)}, 'links': {rel: target}, 'dirs': n,
    'skipped': n}. Symlinks stay symlinks; sockets/fifos/devices are skipped and counted."""
    out = {"files": {}, "links": {}, "dirs": 1, "skipped": 0}
    st = os.lstat(src)
    if not stat.S_ISDIR(st.st_mode):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if stat.S_ISREG(st.st_mode):
            out["files"][""] = copy_hash(src, dst)
        elif stat.S_ISLNK(st.st_mode):
            os.symlink(os.readlink(src), dst)
            out["links"][""] = os.readlink(src)
        else:
            out["skipped"] += 1
        return out
    os.makedirs(dst)
    for root, dirs, files in os.walk(src, followlinks=False):
        rel = os.path.relpath(root, src)
        base = dst if rel == "." else os.path.join(dst, rel)
        for d in list(dirs):
            sp = os.path.join(root, d)
            if os.path.islink(sp):
                dirs.remove(d)
                os.symlink(os.readlink(sp), os.path.join(base, d))
                out["links"][os.path.normpath(os.path.join(rel, d))] = os.readlink(sp)
            else:
                os.makedirs(os.path.join(base, d), exist_ok=True)
                out["dirs"] += 1
        for f in files:
            sp = os.path.join(root, f)
            relp = os.path.normpath(os.path.join(rel, f))
            mode = os.lstat(sp).st_mode
            if stat.S_ISLNK(mode):
                os.symlink(os.readlink(sp), os.path.join(base, f))
                out["links"][relp] = os.readlink(sp)
            elif stat.S_ISREG(mode):
                out["files"][relp] = copy_hash(sp, os.path.join(base, f))
            else:
                out["skipped"] += 1
    return out


def verify_copy(dst: str, expect: dict) -> dict:
    """Independent read-back of dst against what copy_tree recorded: every file's
    sha256 and size (read from the device, not the page cache), every symlink target,
    and the file, byte, link and directory counts."""
    bad: list[str] = []
    n_files = n_bytes = n_links = 0
    n_dirs = 1
    if "" in expect["files"] or "" in expect["links"]:        # the entry was a single file/link
        items = [("", dst)]
        n_dirs = expect["dirs"]
    else:
        items = []
        for root, dirs, files in os.walk(dst, followlinks=False):
            rel = os.path.relpath(root, dst)
            for name in dirs + files:
                p = os.path.join(root, name)
                items.append((os.path.normpath(os.path.join(rel, name)), p))
                if name in dirs and not os.path.islink(p):
                    n_dirs += 1
    for relp, p in items:
        if os.path.islink(p):
            n_links += 1
            if expect["links"].get(relp) != os.readlink(p):
                bad.append("link:" + relp)
        elif os.path.isfile(p):
            try:
                sha = sha_file(p, drop_cache=True)
                size = os.path.getsize(p)
            except OSError:
                bad.append("unreadable:" + relp)
                continue
            n_files += 1
            n_bytes += size
            exp = expect["files"].get(relp)
            if exp is None or exp[0] != sha or exp[1] != size:
                bad.append("mismatch:" + relp)
    exp_bytes = sum(v[1] for v in expect["files"].values())
    ok = (not bad and n_files == len(expect["files"]) and n_bytes == exp_bytes
          and n_links == len(expect["links"]) and n_dirs == expect["dirs"])
    return {"ok": ok, "files": n_files, "bytes": n_bytes, "links": n_links, "dirs": n_dirs,
            "expected_files": len(expect["files"]), "expected_bytes": exp_bytes,
            "bad": bad[:5], "bad_count": len(bad)}


def remove_tree(path: str) -> list[str]:
    errors: list[str] = []
    if os.path.islink(path) or not os.path.isdir(path):
        try:
            os.unlink(path)
        except OSError as exc:
            errors.append(str(exc))
        return errors
    for root, dirs, files in os.walk(path, topdown=False, followlinks=False):
        for f in files:
            try:
                os.unlink(os.path.join(root, f))
            except OSError as exc:
                errors.append(str(exc))
        for d in dirs:
            p = os.path.join(root, d)
            try:
                os.unlink(p) if os.path.islink(p) else os.rmdir(p)
            except OSError as exc:
                errors.append(str(exc))
    try:
        os.rmdir(path)
    except OSError as exc:
        errors.append(str(exc))
    return errors


def sums_line(sha: str, rel: str) -> str:
    if "\\" in rel or "\n" in rel:
        return "\\%s  %s\n" % (sha, rel.replace("\\", "\\\\").replace("\n", "\\n"))
    return "%s  %s\n" % (sha, rel)


def inside(child: str, parent: str) -> bool:
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c.startswith(p.rstrip(os.sep) + os.sep)


def apply_entry(e: dict, run_dir: Path | None, sums_fh, now_fn=time.time) -> dict:
    """Archive (when the verdict says so) and delete one entry. Never raises."""
    res = {"session": e["session"], "name": e["name"], "verdict": e["verdict"],
           "files": e["files"], "bytes": e["bytes"], "disk_bytes": e["disk_bytes"],
           "newest": utc_stamp(e["newest"]), "at": utc_stamp(now_fn()), "outcome": None}
    try:
        if not inside(e["path"], e["scratch"]) or os.path.islink(e["path"]):
            res["outcome"] = "refused: path is not a real child of its scratch dir"
            return res
        if e["verdict"] == "archive-then-delete":
            final = run_dir / e["session"] / e["name"]
            part = final.with_name(final.name + ".partial")
            os.makedirs(final.parent, exist_ok=True)
            if final.exists() or part.exists():
                res["outcome"] = "refused: archive path already exists"
                return res
            rec = copy_tree(e["path"], str(part))
            if hasattr(os, "sync"):
                os.sync()                       # push the copy to the device before it is read back
            ver = verify_copy(str(part), rec)
            res["archive"] = {k: ver[k] for k in ("ok", "files", "bytes", "links", "bad_count")}
            res["archive"]["skipped_special"] = rec["skipped"]
            if not ver["ok"] or rec["skipped"]:
                os.replace(part, str(final) + ".FAILED")
                res["outcome"] = "archive-failed: source kept (%s)" % (
                    "special files skipped" if ver["ok"] else "read-back mismatch")
                return res
            os.replace(part, final)
            for rel, (sha, _) in sorted(rec["files"].items()):
                sums_fh.write(sums_line(sha, "/".join([e["session"], e["name"]] + ([rel] if rel else []))))
            sums_fh.flush()
            os.fsync(sums_fh.fileno())
        fresh = walk_entry(e["path"])
        if (fresh["files"], fresh["bytes"], fresh["newest"]) != (e["files"], e["bytes"], e["newest"]):
            res["outcome"] = "kept: changed since enumeration"
            return res
        errs = remove_tree(e["path"])
        res["outcome"] = "deleted" if not errs and not os.path.lexists(e["path"]) else "delete-incomplete"
        if errs:
            res["errors"] = errs[:3]
    except Exception as exc:                      # one entry never stops the run
        res["outcome"] = "error: %s" % str(exc)[:200]
    return res


def write_receipt(run_dir: Path, header: dict, results: list[dict], status: str) -> None:
    done = [r for r in results if r["outcome"] == "deleted"]
    arch = [r for r in done if r["verdict"] == "archive-then-delete"]
    other = [r for r in results if r["outcome"] != "deleted"]
    lines = [
        "# RECEIPT: session scratch sweep",
        "",
        "status: %s" % status,
        "when: %s (UTC) by agent %s, goal %s" % (header["started"], header["agent"], GOAL_ID),
        "what: stale top-level entries of agents/%s/sessions/<SID>/scratch older than %s days; "
        "entries named in a durable store were COPIED here first, every file read back "
        "(sha256, count, bytes) before the source was removed; uncited entries were removed "
        "after manifest.jsonl recorded them." % (header["agent"], header["min_age_days"]),
        "",
        "deleted: %d entries, %d files, %.2f GiB on disk (%d archived first: %d files, %.2f GiB)" % (
            len(done), sum(r["files"] for r in done), sum(r["disk_bytes"] for r in done) / GIB,
            len(arch), sum(r["files"] for r in arch), sum(r["disk_bytes"] for r in arch) / GIB),
        "not deleted: %d (see results.jsonl, field outcome)" % len(other),
        "",
        "files: manifest.jsonl (the plan), results.jsonl (what happened per entry), "
        "SHA256SUMS (verify: cd <this dir> && sha256sum -c SHA256SUMS), verify.json",
        "",
        "RESTORE: copy <this dir>/<session>/<name> into a NEW directory outside "
        "agents/*/sessions/*/scratch, then run the sha256sum check above. Do not restore into "
        "a running session's scratch dir: the next sweep will see it as old again.",
        "",
    ]
    tmp = run_dir / "RECEIPT.md.tmp"
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, run_dir / "RECEIPT.md")


def dest_check(dest: Path, scratch_dirs: list[str], need: int, same_device_ok: bool) -> str | None:
    """None when usable, else why not."""
    if not dest.is_dir():
        return "archive destination %s does not exist (create it first; a typo must not create a tree)" % dest
    if not os.access(dest, os.W_OK | os.X_OK):
        return "archive destination is not writable"
    for sc in scratch_dirs:
        if inside(str(dest), sc) or os.path.realpath(str(dest)) == os.path.realpath(sc):
            return "archive destination is inside a scratch dir that this run deletes from"
    if not same_device_ok:
        dd = os.stat(dest).st_dev
        for sc in scratch_dirs:
            if os.stat(sc).st_dev == dd:
                return "archive destination is on the same device as the scratch (not off-pool)"
    free = shutil.disk_usage(dest).free
    if free < int(need * 1.1) + 64 * MIB:
        return "archive destination has %.1f GiB free, plan needs %.1f GiB" % (free / GIB, need / GIB)
    return None


def run_apply(entries: list[dict], *, agent: str, min_age_days: float, archive_to: Path | None,
              log_base: Path, limit: int | None, now_fn=time.time) -> tuple[Path, list[dict]]:
    todo = sorted((e for e in entries if e["verdict"] in ("delete", "archive-then-delete")),
                  key=lambda e: e["newest"])
    if limit is not None:
        todo = todo[:limit]
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now_fn()))
    base = archive_to if archive_to is not None else log_base
    run_dir = base / ("scratch-sweep-%s-%s" % (agent, stamp))
    os.makedirs(run_dir)
    header = {"agent": agent, "started": utc_stamp(now_fn()), "min_age_days": min_age_days}
    with open(run_dir / "manifest.jsonl", "w", encoding="utf-8") as mf:
        for e in todo:
            row = {k: e[k] for k in ("session", "name", "kind", "verdict", "reason", "files", "bytes",
                                     "disk_bytes", "age_days", "cited_by", "git_risk")}
            row["newest"] = utc_stamp(e["newest"])
            mf.write(json.dumps(row) + "\n")
        mf.flush()
        os.fsync(mf.fileno())
    write_receipt(run_dir, header, [], "IN-PROGRESS")
    results: list[dict] = []
    with open(run_dir / "SHA256SUMS", "w", encoding="utf-8") as sums, \
            open(run_dir / "results.jsonl", "w", encoding="utf-8") as rf:
        for e in todo:
            r = apply_entry(e, run_dir, sums, now_fn)
            results.append(r)
            rf.write(json.dumps(r) + "\n")
            rf.flush()
    bad = [r for r in results if r["outcome"] != "deleted"]
    write_receipt(run_dir, header, results, "COMPLETE" if not bad else "PARTIAL")
    (run_dir / "verify.json").write_text(json.dumps({
        "planned": len(todo), "deleted": len(results) - len(bad), "not_deleted": len(bad),
        "archived_ok": sum(1 for r in results if r.get("archive", {}).get("ok"))}, indent=1) + "\n",
        encoding="utf-8")
    return run_dir, results


# -- rendering / CLI ----------------------------------------------------------

def render(entries: list[dict], meta: dict, top: int, verdicts: list[str]) -> str:
    t = totals(entries)
    out = ["session-scratch-sweep %s  agent=%s  min-age=%gd  at %s UTC" % (
        meta["mode"], meta["agent"], meta["min_age_days"], meta["at"]),
        "scratch: %d session dir(s), %d top-level entries, %.2f GiB on disk (%.2f GiB apparent)" % (
            meta["sessions"], len(entries), sum(e["disk_bytes"] for e in entries) / GIB,
            sum(e["bytes"] for e in entries) / GIB),
        "citation corpus: %d files, %.2f GB read, %d unreadable, control %s (%s)" % (
            meta["corpus"]["files"], meta["corpus"]["bytes"] / 1e9, meta["corpus"]["unreadable"],
            meta["corpus"]["control"], {True: "found", False: "NOT FOUND", None: "none"}[meta["corpus"]["control_ok"]]),
        "live scan: %s, %d processes read, %d unreadable" % (
            "available" if meta["live"]["available"] else "UNAVAILABLE", meta["live"]["scanned"], meta["live"]["unreadable"]),
        "", "%-24s %8s %10s %10s" % ("VERDICT", "ENTRIES", "FILES", "DISK_MiB")]
    for v in ("delete", "archive-then-delete", "keep-cited-no-archive", "keep-live", "keep-young",
              "keep-pinned", "keep-unreadable", "keep-symlink"):
        if v in t:
            out.append("%-24s %8d %10d %10.0f" % (v, t[v]["entries"], t[v]["files"], t[v]["disk_bytes"] / MIB))
    kinds: dict = {}
    for e in entries:
        k = kinds.setdefault(e["kind"], [0, 0])
        k[0] += 1
        k[1] += e["disk_bytes"]
    out.append("kinds: " + ", ".join("%s %d (%.0f MiB)" % (k, v[0], v[1] / MIB) for k, v in sorted(kinds.items())))
    d = t.get("delete", {}).get("disk_bytes", 0)
    a = t.get("archive-then-delete", {}).get("disk_bytes", 0)
    out.append("reclaimable now: %.2f GiB deleted outright + %.2f GiB archived first (needs --archive-to)" % (d / GIB, a / GIB))
    rows = [e for e in entries if not verdicts or e["verdict"] in verdicts]
    rows.sort(key=lambda e: -e["disk_bytes"])
    out += ["", "largest %d%s:" % (min(top, len(rows)), " (verdict %s)" % ",".join(verdicts) if verdicts else ""),
            "%-22s %-13s %6s %8s %9s  %s" % ("NAME", "KIND", "AGE_D", "FILES", "MiB", "VERDICT / REASON")]
    for e in rows[:top]:
        out.append("%-22s %-13s %6.1f %8d %9.1f  %s / %s" % (
            e["name"][:22], e["kind"], e["age_days"], e["files"], e["disk_bytes"] / MIB, e["verdict"], e["reason"][:110]))
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="List, archive and reclaim stale iteration scratch. "
                                 "Dry run unless --apply.")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT"), help="agent whose sessions to sweep (default $MIND_AGENT)")
    ap.add_argument("--sid", action="append", default=[], help="only this session dir (repeatable)")
    ap.add_argument("--min-age-days", type=float, default=DEFAULT_MIN_AGE_DAYS)
    ap.add_argument("--archive-to", help="existing directory on ANOTHER device; entries that need an archive go here first")
    ap.add_argument("--allow-same-device", action="store_true", help="tests only: accept an archive dir on the scratch's own device")
    ap.add_argument("--apply", action="store_true", help="archive/delete for real (default: list only)")
    ap.add_argument("--limit-entries", type=int, help="with --apply: at most N entries, oldest first")
    ap.add_argument("--keep", action="append", default=[], help="never touch this top-level entry name (repeatable)")
    ap.add_argument("--no-git-check", action="store_true", help="skip the uncommitted/unpushed check of git checkouts (they then count as clean)")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--verdict", action="append", default=[], help="list only entries with this verdict (repeatable)")
    ap.add_argument("--manifest", help="write the full per-entry listing here as JSONL")
    ap.add_argument("--format", choices=("human", "json"), default="human")
    return ap


def main(argv: list[str] | None = None, *, now: float | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.agent:
        print("session-scratch-sweep: no --agent and $MIND_AGENT is unset", file=sys.stderr)
        return 3
    from _paths import PROJECT_ROOT, WORLD_DIR, agent_sessions_root, agents_root
    now = now if now is not None else time.time()
    roots = discover(agent_sessions_root(args.agent), args.sid)
    entries = enumerate_entries(roots)
    old = {e["name"] for e in entries if e["newest"] < now - args.min_age_days * 86400}
    world = Path(WORLD_DIR) if WORLD_DIR else None
    control = world_control(world)
    cited, cstats = scan_citations(old, corpus_plan(world, agents_root()), control)
    cited_ok = cstats["files"] > 0 and cstats["control_ok"] is True
    holders, lstats = live_holders(roots)
    archive_ok = False
    dest = Path(args.archive_to) if args.archive_to else None
    if dest is not None:
        need = sum(e["disk_bytes"] for e in entries if e["name"] in old)
        why = dest_check(dest, [sc for _, sc in roots], need, args.allow_same_device)
        if why:
            print("session-scratch-sweep: REFUSED: " + why, file=sys.stderr)
            return 3
        archive_ok = True
    annotate(entries, now=now, min_age_days=args.min_age_days, keep=set(args.keep), archive_ok=archive_ok,
             cited=cited, cited_ok=cited_ok, holders=holders, live_ok=lstats["available"],
             git_check=None if args.no_git_check else git_risk)
    meta = {"mode": "APPLY" if args.apply else "DRY RUN (nothing changed)", "agent": args.agent,
            "min_age_days": args.min_age_days, "at": utc_stamp(now), "sessions": len(roots),
            "corpus": cstats, "live": lstats}
    if args.manifest:
        with open(args.manifest, "w", encoding="utf-8") as fh:
            for e in sorted(entries, key=lambda x: -x["disk_bytes"]):
                fh.write(json.dumps(e) + "\n")
    if args.format == "json":
        print(json.dumps({"meta": meta, "totals": totals(entries),
                          "entries": sorted(entries, key=lambda x: -x["disk_bytes"])[: args.top]}))
    else:
        print(render(entries, meta, args.top, args.verdict))
    if not args.apply:
        return 0
    if not lstats["available"]:
        print("session-scratch-sweep: REFUSED --apply: the live-process scan is unavailable here", file=sys.stderr)
        return 3
    out = sys.stderr if args.format == "json" else sys.stdout
    if not any(e["verdict"] in ("delete", "archive-then-delete") for e in entries):
        print("\nnothing to apply: no entry is deletable under this policy", file=out)
        return 0
    before = shutil.disk_usage(roots[0][1]) if roots else None
    run_dir, results = run_apply(entries, agent=args.agent, min_age_days=args.min_age_days, archive_to=dest,
                                 log_base=Path(PROJECT_ROOT) / "core" / "logs" / "session-scratch-sweep",
                                 limit=args.limit_entries)
    after = shutil.disk_usage(roots[0][1]) if roots else None
    done = [r for r in results if r["outcome"] == "deleted"]
    print("\napplied: %d of %d planned entries deleted (%d files, %.2f GiB on disk); receipt %s" % (
        len(done), len(results), sum(r["files"] for r in done), sum(r["disk_bytes"] for r in done) / GIB, run_dir),
        file=out)
    for r in results:
        if r["outcome"] != "deleted":
            print("  not deleted: %s/%s: %s" % (r["session"][:8], r["name"], r["outcome"]), file=out)
    if before and after:
        print("device free GiB: before %.1f, after %.1f (shared device: other writers move this too)" % (
            before.free / GIB, after.free / GIB), file=out)
    return 0 if len(done) == len(results) else 4


if __name__ == "__main__":
    sys.exit(main())
