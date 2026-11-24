#!/usr/bin/env python3
""": compute sha1[:12] content signatures for fresh-eyes-code's
last_fresh_eyes_run record (and the gate's fresh_eyes_last_fire WM record).

Input: JSON array of repo-relative paths via --files-json or stdin.
Output: JSON dict {path: sha1_12} on stdout.

Files unreadable at hash time are silently omitted from the output dict.
The reader treats missing entries as "no signature available for this path"
and falls back to path-only coverage (backward-compat with pre-573 records).

Path resolution: a world/ or meta/ path resolves through _paths to the
configured external directory; any other path joins PROJECT_ROOT (fallback CWD).

file_sig is the ONE signature algorithm. Both writers (this CLI and the
post-state-update-gate.sh fresh_eyes_last_fire writer) and the reader
(_fresh_eyes_coverage_check.py) import it, so a recorded signature is always
compared with one computed the same way.

Usage:
  py -3 core/scripts/_fresh_eyes_signatures.py --files-json '["a.sh","b.sh"]'
  echo '["a.sh","b.sh"]' | py -3 core/scripts/_fresh_eyes_signatures.py
"""
import argparse
import hashlib
import json
import os
import sys

#  / : force utf-8 on stdin/stdout/stderr (covers Windows
# cp1252 fallback when callers bypass the _platform.sh PYTHONIOENCODING=utf-8
# shim). Closes acceptance (4) of  — stdin-ingest sweep.
from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()


# Recorded for a file the review has no Phase 1 hash for. sha1[:12] is 12 hex characters,
# so this value can never equal a computed signature.
NO_SNAPSHOT = "no-snapshot"


def file_sig(rel_path, root):
    """sha1[:12] of a file's content with CRLF read as LF; None if unreadable.

    git checks one commit out with CRLF line endings on a Windows box
    (core.autocrlf) and with LF elsewhere. Over raw bytes, a record written on
    one box never matched a reading on the other, so every cross-platform
    record read as an amend.

    world/ and meta/ are virtual prefixes for external directories, so they
    resolve through _paths (guard-132). Joined onto root they named a file that
    does not exist, and no world or meta file was ever signed (g-115-11454)."""
    try:
        if rel_path.startswith(("world/", "meta/")):
            import _paths  # only these prefixes need the configured external dirs
            full = _paths.resolve_file_path(rel_path)
        else:
            full = os.path.join(root, rel_path) if root else rel_path
        with open(full, "rb") as f:
            return hashlib.sha1(f.read().replace(b"\r\n", b"\n")).hexdigest()[:12]
    except (OSError, IOError, RuntimeError):  # RuntimeError: that dir is not configured
        return None


def compute_signatures(files, root):
    sigs = {}
    for p in files:
        if not isinstance(p, str) or not p.strip():
            continue
        sig = file_sig(p, root)
        if sig is not None:
            sigs[p] = sig
    return sigs


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--files-json", help="JSON array of paths; default: read stdin")
    ap.add_argument("--snapshot-to", metavar="PATH",
                    help="also write the computed dict to PATH (Phase 1: the hashes of the files as they are "
                         "about to be reviewed, g-115-11266)")
    ap.add_argument("--from-snapshot", metavar="PATH",
                    help="print the dict stored at PATH, limited to the given files, instead of hashing the "
                         "current files (Phase 5b: the review-time hashes). A missing or unreadable snapshot, "
                         "or a file the snapshot lacks, prints the no-snapshot sentinel for it and a warning, "
                         "so the reader counts it not covered rather than covered whatever it holds")
    args = ap.parse_args()
    raw = args.files_json if args.files_json is not None else sys.stdin.read()
    try:
        files = json.loads(raw)
    except (ValueError, TypeError, json.JSONDecodeError):
        print("{}")
        return 0
    if not isinstance(files, list):
        print("{}")
        return 0
    if args.from_snapshot:
        try:
            with open(args.from_snapshot, encoding="utf-8") as fh:
                stored = json.load(fh)
            if not isinstance(stored, dict):
                raise ValueError("not a JSON object")
        except (OSError, ValueError) as exc:
            # A record with no signatures counts its files as covered whatever they hold (the
            # reader's path-only branch), so a missing snapshot would suppress a partner review of any
            # later edit. A sentinel no hash equals makes the reader take the sig_conflict branch
            # instead: not covered, fails toward review ().
            print(f"_fresh_eyes_signatures: no usable snapshot at {args.from_snapshot} ({exc}); "
                  f"recording {NO_SNAPSHOT!r} for each file, so a later edit is not read as covered", file=sys.stderr)
            print(json.dumps({p: NO_SNAPSHOT for p in files if isinstance(p, str) and p.strip()}))
            return 0
        print(json.dumps({p: stored.get(p, NO_SNAPSHOT) for p in files if isinstance(p, str) and p.strip()}))
        return 0
    root = os.environ.get("PROJECT_ROOT") or os.getcwd()
    sigs = compute_signatures(files, root)
    if args.snapshot_to:
        staging = args.snapshot_to + ".tmp"
        with open(staging, "w", encoding="utf-8") as fh:
            json.dump(sigs, fh)
        os.replace(staging, args.snapshot_to)
    print(json.dumps(sigs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
