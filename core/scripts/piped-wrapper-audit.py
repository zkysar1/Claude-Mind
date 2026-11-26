#!/usr/bin/env python3
"""Layer C detective for the piped-wrapper triad ().

Refuse a close, gate or store-write wrapper piped into a trimming reader (head, tail, grep, sed, awk, cut), which cuts the wrapper off with SIGPIPE or replaces its exit status

Reports only; never mutates. Reuses the SAME predicate the gate uses
(_piped_wrapper_predicate.decide), so a corpus hit here and a deny there cannot
disagree.

WHY THIS LAYER EXISTS AT ALL: the gate fails open by contract, and a hook can
be skipped (timeout, an unwired settings.json, a shell that never fires it).
This sweep is what makes that recoverable -- without it, a silently-inert gate
and a genuinely clean corpus are the same observation.

Two modes. Plain: each file is scanned line by line (scripts, skill text). --transcripts: each path is a
Claude Code transcript (.jsonl) or a directory of them; every UNIQUE Bash tool_use id is judged once (g-115-14082), because
a transcript repeats a block and a rate over repeats is wrong (a first measurement read 558 where 365 were
real). The denominator is printed beside the count, so a zero cannot be mistaken for an unread corpus.
"""

import argparse
import collections
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _piped_wrapper_predicate import decide  # noqa: E402


def scan(paths):
    """Yield (path, lineno, reason) for every line the predicate refuses."""
    for p in paths:
        try:
            text = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            try:
                reason = decide(line)
            except Exception:
                continue
            if reason:
                yield (str(p), n, reason)


def _transcript_files(paths):
    for p in map(Path, paths):
        yield from (sorted(p.glob("*.jsonl")) if p.is_dir() else [p])


def scan_transcripts(paths):
    """Return (files, unique_bash_calls, hits) where a hit is (path, lineno, reason)."""
    files, seen, hits = 0, set(), []
    for f in _transcript_files(paths):
        files += 1
        try:
            fh = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for n, line in enumerate(fh, 1):
                if '"tool_use"' not in line:
                    continue
                try:
                    content = (json.loads(line).get("message") or {}).get("content")
                except ValueError:
                    continue
                for b in content if isinstance(content, list) else ():
                    if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash") or b.get("id") in seen:
                        continue
                    seen.add(b.get("id"))
                    try:
                        reason = decide((b.get("input") or {}).get("command") or "")
                    except Exception:
                        continue
                    if reason:
                        hits.append((str(f), n, reason))
    return files, len(seen), hits


def main() -> int:
    ap = argparse.ArgumentParser(description="Layer C detective for piped-wrapper")
    ap.add_argument("paths", nargs="*", help="files to scan (with --transcripts: transcript files or directories)")
    ap.add_argument("--transcripts", action="store_true", help="read Claude Code transcripts; judge each unique Bash call once")
    ap.add_argument("--show", type=int, default=20, help="most hits to print (default 20)")
    ap.add_argument("--exit-on-hits", action="store_true", help="exit 1 when hits are found (for CI); default reports only")
    args = ap.parse_args()

    if args.transcripts:
        files, calls, hits = scan_transcripts(args.paths)
        for path, n, reason in hits[:args.show]:
            print(f"{path}:{n}: {reason[:90]}")
        by_script = collections.Counter((re.match(r"REFUSED: (\S+)", r) or [None, "?"])[1] for _p, _n, r in hits)
        for script, c in by_script.most_common():
            print(f"  {c:5d} {script}")
        rate = f"{100 * len(hits) / calls:.3f}%" if calls else "n/a (no Bash calls read)"
        print(f"[piped-wrapper-audit] {calls} unique Bash call(s) in {files} file(s), {len(hits)} refused ({rate})")
    else:
        hits = list(scan(args.paths))
        for path, n, reason in hits:
            print(f"{path}:{n}: {reason[:90]}")
        # POSITIVE CONTROL for the reader: a zero here means nothing unless the
        # scan actually addressed files. Print the denominator beside the count.
        print(f"[piped-wrapper-audit] {len(hits)} hit(s) across {len(args.paths)} file(s) scanned")
    return 1 if (hits and args.exit_on_hits) else 0


if __name__ == "__main__":
    sys.exit(main())
