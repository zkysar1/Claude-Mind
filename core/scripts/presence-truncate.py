#!/usr/bin/env python3
"""Keep the last N entries of every world/presence/<agent>.jsonl (aspirations-consolidate Step 5.5).

Cross-agent presence (g-115-411) appends to one file per agent; the cap bounds
each to about 140 KB at 1000 entries against a write rate near 672 KB/day. Each
file is rewritten under the store lock (`_fileops.locked_modify_jsonl`), so a
concurrent presence write is never clobbered. With no presence files it does
nothing.

WHY THIS IS A SCRIPT. The step used to be a shell loop around an inline Python
one-liner, and from g-115-411 until 2026-08-07 it never truncated anything on
any box (g-115-5023): the child read os.environ['CORE_ROOT'], which _paths.sh
assigns but does not export, so it raised KeyError; `2>/dev/null` swallowed
the traceback; and `|| true` forced rc 0, so the command could not fail and an
observer narrating success was narrating rc 0. Measured before that fix: 4.9 MB
/ 30,411 lines, 2.9 MB / 18,067 and 1.2 MB / 7,183 on three boxes, unchanged by
a run that returned 0. So: no environment lookups for paths, every failure is
printed and named, and the exit code is 1 when any file was left unbounded.
Callers must not add `2>/dev/null` or `|| true`.

Prints {"keep", "files": [{"path", "before", "after", "truncated"}], "failed":
[{"path", "error"}]}. Exit 0 all done or nothing to do, 1 any file failed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

DEFAULT_KEEP = 1000


def presence_dir():
    from _paths import WORLD_DIR
    if not WORLD_DIR:
        raise RuntimeError("WORLD_DIR is not resolved; bind an agent or set MIND_WORLD")
    return Path(WORLD_DIR) / "presence"


def truncate_file(path, keep, modify=None):
    if modify is None:
        from _fileops import locked_modify_jsonl as modify
    seen = {}

    def cut(recs):
        seen["before"] = len(recs)
        return recs[-keep:] if keep and len(recs) > keep else recs

    written = modify(path, cut)
    before = seen.get("before", 0)
    after = len(written) if written is not None else min(before, keep)
    return {"path": str(path), "before": before, "after": after, "truncated": after < before}


def truncate_all(directory, keep=DEFAULT_KEEP, modify=None):
    if keep < 1:
        raise ValueError("--keep must be at least 1")
    res = {"keep": keep, "files": [], "failed": []}
    directory = Path(directory)
    if not directory.is_dir():
        return res
    for path in sorted(directory.glob("*.jsonl")):
        if not path.is_file():
            continue
        try:
            res["files"].append(truncate_file(path, keep, modify))
        except Exception as e:  # every failure is named, never swallowed
            res["failed"].append({"path": str(path), "error": f"{type(e).__name__}: {e}"})
            print(f"[consolidate] WARN: presence truncation FAILED for {path} — file left unbounded: {e}",
                  file=sys.stderr)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    ap.add_argument("--dir", help="presence directory (default: world/presence)")
    a = ap.parse_args(argv)
    try:
        res = truncate_all(Path(a.dir) if a.dir else presence_dir(), a.keep)
    except (RuntimeError, ValueError) as e:
        print(f"[consolidate] WARN: presence truncation did not run: {e}", file=sys.stderr)
        print(json.dumps({"error": str(e)}))
        return 1
    print(json.dumps(res, indent=2))
    return 1 if res["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
