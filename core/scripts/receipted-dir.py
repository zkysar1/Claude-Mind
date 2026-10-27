#!/usr/bin/env python3
"""receipted-dir.py — is this directory a receipted archive? ()

The command-line face of temp_decisions.is_receipted_dir, the one receipt
predicate every keep decision uses: a top-level RECEIPT or RECEIPT.* file, in
any case, or an .archive-marker. It is for shell steps that would otherwise
re-derive the predicate. encode-session's scratch cleanup did, with `ls "$S"`
on a variable defined nowhere, so a typo printed nothing, read as "no
receipt", and the dir was deleted.

Exit 0: receipted, keep it. 1: not receipted. 2: the directory is missing or
cannot be read, or the usage is wrong. 2 never means "no receipt": keep the dir.

Usage: bash core/scripts/receipted-dir.sh <dir>
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import temp_decisions  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: receipted-dir.sh <dir>", file=sys.stderr)
        return 2
    d = Path(argv[0])
    try:
        # is_receipted_dir answers False for a dir it cannot read, and that
        # False must not reach a caller as "not receipted, delete it".
        with os.scandir(d):
            pass
    except OSError as e:
        print(f"receipted-dir: cannot read {d}: {e}", file=sys.stderr)
        return 2
    if temp_decisions.is_receipted_dir(d):
        print(f"receipted: {d}")
        return 0
    print(f"not receipted: {d}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
