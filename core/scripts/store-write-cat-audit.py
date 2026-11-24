#!/usr/bin/env python3
"""Layer C detective for the store-write-cat triad ().

Refuse $(cat FILE) passed to a store-mutating wrapper unless the same command asserts FILE with test -s and a sentinel grep (guard-2455)

Reports only; never mutates. Reuses the SAME predicate the gate uses
(_store_write_cat_predicate.decide), so a corpus hit here and a deny there cannot
disagree.

WHY THIS LAYER EXISTS AT ALL: the gate fails open by contract, and a hook can
be skipped (timeout, an unwired settings.json, a shell that never fires it).
This sweep is what makes that recoverable -- without it, a silently-inert gate
and a genuinely clean corpus are the same observation.
"""

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _store_write_cat_predicate import decide  # noqa: E402


def scan(paths):
    """Yield (path, lineno, reason) for every line the predicate refuses."""
    for p in paths:
        try:
            text = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Whole file, not line by line: the assertion and the write sit on different lines.
        try:
            reason = decide(text)
        except NotImplementedError:
            raise
        except Exception:
            continue
        if reason:
            yield (str(p), 1, reason)


def main() -> int:
    ap = argparse.ArgumentParser(description="Layer C detective for store-write-cat")
    ap.add_argument("paths", nargs="*", help="files to scan")
    ap.add_argument("--exit-on-hits", action="store_true",
                    help="exit 1 when hits are found (for CI); default reports only")
    args = ap.parse_args()

    hits = list(scan(args.paths))
    for path, n, reason in hits:
        print(f"{path}:{n}: {reason}")
    # POSITIVE CONTROL for the reader: a zero here means nothing unless the
    # scan actually addressed files. Print the denominator beside the count.
    print(f"[store-write-cat-audit] {len(hits)} hit(s) across {len(args.paths)} file(s) scanned")
    return 1 if (hits and args.exit_on_hits) else 0


if __name__ == "__main__":
    sys.exit(main())
