#!/usr/bin/env python3
"""framework-update-preflight.py — the read-only half of /update-framework, in one call.

WHY THIS EXISTS (LLM-usage reduction): /update-framework is fired by a recurring
goal, and on a git-fed Mind its expected steady state is a NO-OP ("a no-op run is
the expected steady state", SKILL.md Step 3A.4). Reaching that verdict cost the
model six or more hand-run Bash calls every time: read ENVIRONMENT_ID, check the
registry entry, find the newest tag, list dirty framework paths, fetch, read the
installed tag, compare it with the newest, read origin/main's __version__, and
intersect the dirty set with the incoming set. None of that needs judgment. This
script runs those reads and returns one verdict; the model acts only on what is
left: cleaning a dirty framework path, the merge itself, the daemon, the record,
the suite, the seed-delta, and the board post when the push hop is unfinished.

It changes nothing in the working tree. Its one network call is
`git fetch --tags` (framework_pull.fetch_tags), from the remote `framework` where
there is one: a Mind kept in a repository of its own has another `origin` (§h).

Verdicts (field `verdict`):
  refuse      — dev origin, this checkout cannot name itself (Step 1), or it was
                cloned before the releases' history started anew. Stop.
  transplant  — no v* tag in this repo: run framework-pull.sh (Step 3B).
  interrupted — an update to `target` was cut off: finish it (Step 3A.1) before
                anything else. Its half-written files are not this install's work.
  error       — the fetch failed; staleness is never concluded unfetched (rb-4716).
  noop        — the installed tag is the newest, or this install went back from the
                newest and waits for a newer one: close ROUTINE naming both tags.
  blocked     — a dirty path is also in the incoming set (C5): resolve it first.
  adopt       — merge `newest` (Step 3A).
Whatever the verdict but `interrupted`, a non-empty `dirty_framework` list is
this install's own uncommitted work.

Tag order, the installed-release reader, the fetch and the dirty-file list are
framework_pull.py's own functions, imported, so the two cannot disagree.

Usage:
  bash core/scripts/framework-update-preflight.sh [--no-fetch]
Exit: 0 with a verdict on stdout (JSON) | 1 internal error.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import framework_pull as fp  # noqa: E402
from _runtime_bash import BASH  # noqa: E402  (guard-580: never bare "bash")

DEV_ORIGIN = "ayoai-mind"
FRAMEWORK_PATHS = ("core", ".claude", "mind_api", "CLAUDE.md")


def read_env_id() -> tuple[int, str]:
    """ENVIRONMENT_ID through env-read.sh, the call Step 1 makes."""
    try:
        p = subprocess.run([BASH, (SCRIPTS_DIR / "env-read.sh").as_posix(), "value",
                            "ENVIRONMENT_ID"], capture_output=True, text=True, timeout=60)
        return p.returncode, (p.stdout or "").strip()
    except Exception:  # noqa: BLE001 — an unreadable id is a refusal, not a crash
        return 127, ""


def newest_release(root: Path) -> str | None:
    """The newest release tag here: one whose own files name it. A Mind in its owner's repository may hold `v` tags of
    the owner's, and one of those taken for the newest release would answer "went back from it" for good."""
    tags = sorted((t for t in fp.list_tags(root) if fp.semver_key(t)), key=fp.semver_key, reverse=True)
    return next((t for t in tags if fp.tree_version(root, t) == t), None)


def cut_off_target(root: Path, installed: str | None, newest: str) -> str | None:
    """The release an update was on its way to when it was cut off, or None.

    framework-merge.sh leaves a note while it runs. A plain `git merge` leaves only its half: uncommitted
    files that already are the incoming release's.
    """
    rc, txt, _ = fp.git(root, "rev-parse", "--git-path", "framework-merge")
    note = root / txt.strip()
    if rc == 0 and note.is_file():
        words = note.read_text(encoding="utf-8", errors="replace").split()
        return words[1] if len(words) > 1 else newest
    busy = overlap(root, installed, newest)
    return newest if len(fp.files_as_in(root, busy, root, newest)) * 2 > len(busy) else None


def cloned_before(root: Path, newest: str) -> bool:
    """framework-merge.sh's rule of that name: no commit in common with the release, yet commits of the releases are in this
    history under their old ids, with the same times and title."""
    if fp.git(root, "merge-base", "HEAD", newest)[0] == 0:
        return False
    theirs, ours = (set(fp.git(root, "log", "--format=%at %ct %s", c, "--")[1].splitlines()) for c in (newest, "HEAD"))
    return not theirs.isdisjoint(ours)


def overlap(root: Path, installed: str | None, newest: str) -> list:
    """C5: this checkout's uncommitted files that the way from the installed release to `newest` changes."""
    base = installed if installed and fp.tag_sha(root, installed) else "HEAD"
    return sorted(set(fp.dirty_files(root)) & set(fp.range_files(root, base, newest)))


def preflight(root: Path, world_dir: Path | None, env_rc: int, env_id: str,
              fetch: bool = True) -> dict:
    out = {"verdict": None, "reason": "", "env_id": env_id or None, "shape": None,
           "installed": None, "installed_source": None, "stale_record": None, "newest": None, "target": None,
           "origin_main_version": None, "push_hop_unfinished": False,
           "dirty_framework": [], "framework_origin": None, "overlap": []}

    # Step 1 — refuse at the dev origin, or when this checkout cannot name itself.
    if env_id == DEV_ORIGIN:
        out.update(verdict="refuse", reason="dev origin never pulls from staging")
        return out
    if env_rc != 0 or not env_id or not (
            root / "core" / "config" / "environments" / f"{env_id}.yaml").is_file():
        out.update(verdict="refuse", reason="this checkout cannot identify itself "
                   "(ENVIRONMENT_ID empty, unreadable or unregistered). A Mind on one machine of its own "
                   "sets ENVIRONMENT_ID=local in .env.local")
        return out

    # Step 2 — shape.
    if newest_release(root) is None:
        out.update(verdict="transplant", shape="transplant",
                   reason="no v* release tag in this repo: run framework-pull.sh")
        return out
    out["shape"] = "git-fed"

    # Step 3A.1 — dirty framework paths (reported; cleaning them is the model's step).
    rc, txt, _ = fp.git(root, "status", "--porcelain", "--", *FRAMEWORK_PATHS)
    # fp.git strips stdout, so the first line may have lost its leading status
    # column: split on whitespace, as fp.dirty_files does, never slice at [3:].
    out["dirty_framework"] = [parts[1].strip() for parts in
                              (l.strip().split(None, 1) for l in txt.splitlines())
                              if len(parts) == 2] if rc == 0 else []
    try:
        import _framework_origin  # type: ignore
        out["framework_origin"] = _framework_origin.framework_origin(root, env_id)
    except Exception:  # noqa: BLE001 — informational only
        pass

    # The installed release: what the committed files say, then the record, then `git describe`.
    installed, record = fp.tree_version(root), None
    if world_dir is not None:
        p = Path(world_dir) / "installed-release.yaml"
        if p.is_file():
            record = fp.parse_installed_release(
                p.read_text(encoding="utf-8", errors="replace")).get("installed_tag")
    if installed:
        out["installed_source"] = "HEAD:mind_api/src/__init__.py"
        out["stale_record"] = record if record and record != installed else None
    elif record:
        installed, out["installed_source"] = record, "installed-release.yaml"
    else:
        rc, txt, _ = fp.git(root, "describe", "--tags", "--abbrev=0", "HEAD")
        if rc == 0 and txt:
            installed, out["installed_source"] = txt, "git describe"
    out["installed"] = installed

    # An update that was cut off, before the fetch: finishing it needs no network.
    out["target"] = cut_off_target(root, installed, newest_release(root))
    if out["target"]:
        out.update(verdict="interrupted", reason=f"an update from {installed} to {out['target']} was cut off")
        return out

    # Step 3A.2 — fetch first, never conclude staleness unfetched. A clone that has a tag of its own under a release's
    # name keeps it: git takes every other ref, names no error and returns 1.
    own = ["framework"] if "framework" in fp.git(root, "remote")[1].split() else []
    if fetch:
        rc, _, err = fp.fetch_tags(root, *own)
        if rc not in (0, 1) or (rc == 1 and ("fatal:" in err or "error:" in err)):
            out.update(verdict="error", reason=f"git fetch --tags failed: {err[:200]}")
            return out

    # Step 3A.3 — newest, and the version on staging's main.
    newest = newest_release(root)
    out["newest"] = newest
    main_version = fp.tree_version(root, "framework/main" if own else "origin/main")
    if main_version:
        out["origin_main_version"] = main_version[1:]
        kv, kn = fp.semver_key(main_version), fp.semver_key(newest)
        out["push_hop_unfinished"] = bool(kv and kn and kv > kn)

    # Step 3A.4 — no-op.
    status = fp.tag_status(installed, newest)
    if status in ("current", "ahead"):
        out.update(verdict="noop", reason=f"installed {installed} is " + (
            "the newest release" if status == "current" else f"newer than the newest release tag, {newest}"))
        return out
    if cloned_before(root, newest):
        out.update(verdict="refuse", reason="this clone was made before 19 December 2026, when the framework's history "
                   "started anew, and the two are never joined. Clone again and carry your own agents, world and meta "
                   "folders over: SETUP.md, step 7")
        return out
    trees = fp.git(root, "log", "--format=%T", "HEAD")[1].split()
    if fp.git(root, "rev-parse", f"{newest}^{{tree}}")[1] in trees:
        out.update(verdict="noop", reason=f"this install went back from {newest} to {installed} and stays there until a "
                   "newer release, or until someone asks for it (Step 3A, 'Going back')")
        return out

    # Step 3A.5 — disjointness (C5): the dirty set must not meet the incoming set.
    out["overlap"] = overlap(root, installed, newest)
    if out["overlap"]:
        out.update(verdict="blocked", reason="dirty paths are also in the incoming "
                   f"release ({len(out['overlap'])}): resolve or stash, never adopt over them")
        return out
    out.update(verdict="adopt", reason=f"{installed or 'unknown'} -> {newest}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--no-fetch", action="store_true",
                    help="skip git fetch --tags (diagnostics only; a no-op verdict "
                         "from an unfetched repo proves nothing)")
    args = ap.parse_args(argv)
    root = SCRIPTS_DIR.parent.parent
    try:
        from _paths import WORLD_DIR  # type: ignore
        world = Path(WORLD_DIR) if WORLD_DIR else None
    except Exception:  # noqa: BLE001 — fall back to git describe for the installed tag
        world = None
    try:
        env_rc, env_id = read_env_id()
        print(json.dumps(preflight(root, world, env_rc, env_id, fetch=not args.no_fetch),
                         indent=1))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"verdict": None, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
