#!/usr/bin/env python3
"""Read and clear boost_generative_sparks for aspirations-spark, in one call.

program-alignment-record.py sets the working-memory slot boost_generative_sparks
to JSON true after three misaligned Program-alignment verdicts in a row. The
spark phase is its one consumer. It used to read the slot by hand
(`wm-read.sh ... --json`, a string compare against "true") and, on true, clear
it with a second call that had to send the JSON bool `false`, not the string.
This script does both:

    bash core/scripts/boost-sparks-consume.sh

Prints one line on stdout and exits 0:
  BOOST: consumed - read core/config/spark-handlers/program-alignment-boost.md
      the flag was set, and this call cleared it; the spark follows that file
  BOOST: not set
      the flag is false or absent (or another reader consumed it first)

Exits 1 with one line on stderr, and nothing on stdout, when it cannot tell:
the slot cannot be read, holds a value that is neither a bool nor null, or the
clear fails. The flag is then left as it was, for the next spark, so a blind
read never turns into "not set" and a failed clear never loses a fire.

The clear is a compare-and-set on the slot's write counter (wm-ages.sh
update_count, then wm-set.sh --expect-update-count), the same store API the
writer uses. The value is re-read after the counter, so the clear lands only
on the state that was read as true: a writer or another consumer landing in
between makes wm-set refuse (rc 9) with nothing written, and the read and the
clear run again, up to three times. Two consumers can therefore never both
fire on one set, and a set that lands after the clear stays for the next spark.
Why the read is JSON: core/config/rationale/aspirations-spark-phase-notes.md.

    bash core/scripts/boost-sparks-consume.sh --peek

reads the flag and never clears it: `BOOST: set (not cleared)` or `BOOST: not
set`, exit 0; exit 1 and one stderr line when it cannot tell. spark-open.sh
--boost runs it at Step 0.5, so a spark that finds the flag unset skips the
consume call; the clear stays here, just before the handler, as before.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

BOOST = "boost_generative_sparks"
HANDLER = "core/config/spark-handlers/program-alignment-boost.md"
ATTEMPTS = 3
STALE_RC = 9            # wm-set.sh: 409 stale_write, nothing written


class Unreadable(Exception):
    """The flag's state cannot be known, or the clear did not land."""


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _why(rc, so, se):
    return (se or so).strip()[-200:] or "rc %d" % rc


def parse_flag(raw):
    """True or False from `wm-read.sh <slot> --json` output; raise Unreadable otherwise.

    JSON true and the string "true" are set; false, null and the string "false"
    (the shape a mistaken `echo '"false"'` clear stores) are not. `{}` is what
    the read answers when working memory itself is missing or unreadable."""
    try:
        val = json.loads(raw.strip())
    except ValueError:
        raise Unreadable("wm-read printed %r, not JSON" % raw.strip()[:80])
    if val is True or val is False or val is None:
        return bool(val)
    if isinstance(val, str) and val.strip().lower() in ("true", "false"):
        return val.strip().lower() == "true"
    raise Unreadable("%s holds %r, neither a bool nor null" % (BOOST, val))


def read_flag(run):
    rc, so, se = run(_bash("core/scripts/wm-read.sh", BOOST, "--json"))
    if rc != 0:
        raise Unreadable("wm-read.sh %s: %s" % (BOOST, _why(rc, so, se)))
    return parse_flag(so)


def read_token(run):
    """The slot's write counter, the token wm-set.sh --expect-update-count compares."""
    rc, so, se = run(_bash("core/scripts/wm-ages.sh", "--json"))
    if rc != 0:
        raise Unreadable("wm-ages.sh: %s" % _why(rc, so, se))
    try:
        ages = json.loads(so)
    except ValueError:
        raise Unreadable("wm-ages.sh printed %d bytes that are not JSON" % len(so))
    if not isinstance(ages, dict):
        raise Unreadable("wm-ages.sh printed a %s, not an object" % type(ages).__name__)
    meta = ages.get(BOOST)
    if meta is None:
        return 0        # no slot yet: the daemon compares against update_count 0 too
    count = meta.get("update_count", 0) if isinstance(meta, dict) else None
    if not isinstance(count, int) or isinstance(count, bool):
        raise Unreadable("wm-ages.sh carries no integer update_count for %s" % BOOST)
    return count


def consume(run=default_run):
    """'consumed' or 'not_set'; raise Unreadable when the answer is unknown."""
    if not read_flag(run):
        return "not_set"
    for _ in range(ATTEMPTS):
        token = read_token(run)
        if not read_flag(run):          # cleared since the first read
            return "not_set"
        rc, so, se = run(_bash("core/scripts/wm-set.sh", BOOST,
                               "--expect-update-count", str(token)), "false")
        if rc == 0:
            return "consumed"
        if rc != STALE_RC:
            raise Unreadable("the flag is set but the clear failed (wm-set.sh: %s)"
                             % _why(rc, so, se))
    raise Unreadable("the flag is set but %d clears in a row found the slot rewritten "
                     "under them" % ATTEMPTS)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--peek", action="store_true",
                    help="read the flag and report it; never clear it")
    args = ap.parse_args(argv)
    if args.peek:
        try:
            is_set = read_flag(run)
        except Unreadable as exc:
            print("BOOST: unknown - %s" % exc, file=sys.stderr)
            return 1
        print("BOOST: set (not cleared)" if is_set else "BOOST: not set")
        return 0
    try:
        verdict = consume(run)
    except Unreadable as exc:
        print("BOOST: unknown - %s; the flag is left as it was for the next spark" % exc,
              file=sys.stderr)
        return 1
    if verdict == "consumed":
        print("BOOST: consumed - read %s" % HANDLER)
    else:
        print("BOOST: not set")
    return 0


if __name__ == "__main__":
    sys.exit(main())
