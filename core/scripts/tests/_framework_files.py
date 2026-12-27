"""The framework's own files, for a test that scans all of them.

`rglob` also walks what git ignores. A box keeps archived scratch copies under core/logs/ (written by
session-scratch-sweep.py), and a scan that read them went red on copies no commit can hold (g-306-878).
This lists what git could commit: tracked files, and untracked files that are not ignored. A tree with
no .git of its own (an exported copy) is walked.
"""
from __future__ import annotations

import subprocess
from pathlib import Path


def framework_files(repo: Path, folders: tuple[str, ...], suffix: str) -> list[Path]:
    """Files under `folders` of `repo` whose names end in `suffix`, ignored files left out."""
    if not (repo / ".git").exists():  # a directory, or a file in a linked worktree
        return sorted(p for folder in folders for p in (repo / folder).rglob(f"*{suffix}"))
    listed = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *folders],
        capture_output=True, check=True, timeout=120).stdout.decode("utf-8", "surrogateescape")
    names = {n for n in listed.split("\0") if n.endswith(suffix)}
    return sorted(p for p in (repo / n for n in names) if p.is_file())
