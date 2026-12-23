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
`git fetch --tags` (framework_pull.fetch_tags), the same fetch Step 3A.2 runs.

Verdicts (field `verdict`):
  refuse      — dev origin, or this checkout cannot name itself (Step 1). Stop.
  transplant  — no v* tag in this repo: run framework-pull.sh (Step 3B).
  error       — the fetch failed; staleness is never concluded unfetched (rb-4716).
  noop        — the installed tag is the newest: close ROUTINE naming both tags.
  blocked     — a dirty path is also in the incoming set (C5): resolve it first.
  adopt       — merge `newest` (Step 3A.6 onward).
Whatever the verdict, a non-empty `dirty_framework` list is Step 3A.1's work.

Tag order, the installed-release reader, the fetch and the dirty-file list are
framework_pull.py's own functions, imported, so the two cannot disagree.

Usage:
  bash core/scripts/framework-update-preflight.sh [--no-fetch]
Exit: 0 with a verdict on stdout (JSON) | 1 internal error.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import framework_pull as fp  # noqa: E402
from _runtime_bash import BASH  # noqa: E402  (guard-580: never bare "bash")

DEV_ORIGIN = "ayoai-mind"
FRAMEWORK_PATHS = ("core", ".claude", "mind_api", "CLAUDE.md")
_VERSION_RE = re.compile(r"""__version__\s*=\s*["']([^"']+)["']""")


def read_env_id() -> tuple[int, str]:
    """ENVIRONMENT_ID through env-read.sh, the call Step 1 makes."""
    try:
        p = subprocess.run([BASH, (SCRIPTS_DIR / "env-read.sh").as_posix(), "value",
                            "ENVIRONMENT_ID"], capture_output=True, text=True, timeout=60)
        return p.returncode, (p.stdout or "").strip()
    except Exception:  # noqa: BLE001 — an unreadable id is a refusal, not a crash
        return 127, ""


def preflight(root: Path, world_dir: Path | None, env_rc: int, env_id: str,
              fetch: bool = True) -> dict:
    out = {"verdict": None, "reason": "", "env_id": env_id or None, "shape": None,
           "installed": None, "installed_source": None, "newest": None,
           "origin_main_version": None, "push_hop_unfinished": False,
           "dirty_framework": [], "framework_origin": None, "overlap": []}

    # Step 1 — refuse at the dev origin, or when this checkout cannot name itself.
    if env_id == DEV_ORIGIN:
        out.update(verdict="refuse", reason="dev origin never pulls from staging")
        return out
    if env_rc != 0 or not env_id or not (
            root / "core" / "config" / "environments" / f"{env_id}.yaml").is_file():
        out.update(verdict="refuse", reason="this checkout cannot identify itself "
                   "(ENVIRONMENT_ID empty, unreadable or unregistered)")
        return out

    # Step 2 — shape.
    if fp.newest_tag(fp.list_tags(root)) is None:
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

    # Step 3A.2 — fetch first, never conclude staleness unfetched.
    if fetch:
        rc, _, err = fp.fetch_tags(root)
        if rc != 0:
            out.update(verdict="error", reason=f"git fetch --tags failed: {err[:200]}")
            return out

    # Step 3A.3 — newest, installed, origin/main's version.
    newest = fp.newest_tag(fp.list_tags(root))
    out["newest"] = newest
    installed = None
    if world_dir is not None:
        p = Path(world_dir) / "installed-release.yaml"
        if p.is_file():
            installed = fp.parse_installed_release(
                p.read_text(encoding="utf-8", errors="replace")).get("installed_tag")
            if installed:
                out["installed_source"] = "installed-release.yaml"
    if not installed:
        rc, txt, _ = fp.git(root, "describe", "--tags", "--abbrev=0", "HEAD")
        if rc == 0 and txt:
            installed, out["installed_source"] = txt, "git describe"
    out["installed"] = installed
    rc, txt, _ = fp.git(root, "show", "origin/main:mind_api/src/__init__.py")
    m = _VERSION_RE.search(txt) if rc == 0 else None
    if m:
        out["origin_main_version"] = m.group(1)
        kv, kn = fp.semver_key("v" + m.group(1)), fp.semver_key(newest)
        out["push_hop_unfinished"] = bool(kv and kn and kv > kn)

    # Step 3A.4 — no-op.
    if fp.tag_status(installed, newest) == "current":
        out.update(verdict="noop", reason=f"installed {installed} is the newest release")
        return out

    # Step 3A.5 — disjointness (C5): the dirty set must not meet the incoming set.
    incoming = set(fp.range_files(root, "HEAD", newest))
    out["overlap"] = sorted(set(fp.dirty_files(root)) & incoming)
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
