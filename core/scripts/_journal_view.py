#!/usr/bin/env python3
"""_journal_view.py: a plain view of the journal for a host that names one ().

A host that shows an agent's journal reads one plain file. It names that file in
the JOURNAL_VIEW_FILE environment variable, as a path relative to the project
root (the name carries no framework prefix, so a seed's prefix rename leaves it
alone), and journal-append.sh calls this helper after each entry to rewrite it:
a marker first line, then the newest entries first, up to MAX_CHARS characters
in all.

The helper writes only a file it owns. An existing file without the marker on its
first line is left exactly as it is. So is research/journal.md (never generated),
a symlink, a directory, and any target that is absolute, uses "..", or resolves
outside the root. With the variable unset, journal-append.sh never calls this.

Fail-open: any problem is one stderr line and exit 0. The journal entry is
already written, and an iteration close must not die here.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path, PurePosixPath

MARKER = "<!-- journal-view: generated from the framework journal; do not edit -->"
MAX_CHARS = 5000
NEVER_WRITE = "research/journal.md"
_DAY_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
_MIN_CUT = 80  # smaller leftovers are dropped rather than shown as a stub


def _day_files(journal_dir: Path):
    """Dated narrative files (journal/YYYY/MM/YYYY-MM-DD.md), newest day first."""
    for year in sorted(journal_dir.glob("[0-9][0-9][0-9][0-9]"), reverse=True):
        for month in sorted(year.glob("[0-9][0-9]"), reverse=True):
            for day in sorted(month.glob("*.md"), reverse=True):
                if _DAY_FILE.match(day.name) and day.is_file():
                    yield day


def _entries_newest_first(text: str) -> list[str]:
    """A day file's entries, last written first. An entry starts at a "## " line;
    text before the first such line counts as the day's oldest entry."""
    entries: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.startswith("## ") and "".join(current).strip():
            entries.append("\n".join(current).strip())
            current = []
        current.append(line)
    if "".join(current).strip():
        entries.append("\n".join(current).strip())
    return entries[::-1]


def render(journal_dir: Path, max_chars: int = MAX_CHARS) -> str:
    """The view text, or "" when the journal has no entry to show."""
    view = MARKER + "\n"
    for day in _day_files(journal_dir):
        heading = f"\n# {day.stem}\n"
        for entry in _entries_newest_first(day.read_text(encoding="utf-8", errors="replace")):
            piece = f"{heading}\n{entry}\n"
            room = max_chars - len(view)
            if len(piece) > room:
                if room >= _MIN_CUT:
                    view += piece[: room - 2] + "\u2026\n"
                return view
            view += piece
            heading = ""
    return view if view != MARKER + "\n" else ""


def target_path(root: Path, target: str) -> Path | None:
    """The file to write for this target, or None for a target never written."""
    rel = PurePosixPath(target.strip().replace("\\", "/"))
    if not target.strip() or rel.is_absolute() or Path(target).is_absolute() or ".." in rel.parts:
        return None
    path = root / rel
    if path.is_symlink() or path.is_dir():
        return None
    try:
        inside = path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None
    if NEVER_WRITE in (rel.as_posix().lower(), inside.lower()):
        return None
    return path


def owned(path: Path) -> bool:
    """True when the file is absent, or its first line is the marker."""
    try:
        with open(path, "rb") as handle:
            first = handle.readline(len(MARKER) + 8)
    except FileNotFoundError:
        return True
    return first.rstrip(b"\r\n") == MARKER.encode("utf-8")


def write_view(root: Path, journal_dir: Path, target: str) -> str:
    """Rewrite the view file. Returns "" on success, else why nothing was written."""
    path = target_path(root, target)
    if path is None:
        return f"refused target {target!r}"
    if not owned(path):
        return f"left {target} as it is: its first line is not the view marker"
    text = render(journal_dir)
    if not text:
        return "no journal entry to show yet"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rewrite a plain view of the journal.")
    parser.add_argument("--root", required=True, help="project root the target is relative to")
    parser.add_argument("--journal-dir", required=True, help="the agent's journal directory")
    parser.add_argument("--target", required=True, help="view file, relative to the root")
    args = parser.parse_args(argv)
    try:
        problem = write_view(Path(args.root), Path(args.journal_dir), args.target)
    except Exception as exc:  # fail-open by contract
        problem = f"{type(exc).__name__}: {exc}"
    if problem:
        print(f"[journal-view] {problem}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
