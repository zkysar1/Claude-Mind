#!/usr/bin/env python3
"""Record one Program-alignment verdict: the board post plus the streak bookkeeping.

aspirations-select's Self-Alignment Check asks the model, in-turn, whether the
top-ranked goal serves world/program.md. That judgment stays with the model.
What followed it was bookkeeping the model did by hand in up to five calls:
post `goal=...; aligned=...; note=...` to the findings board, read
program_misalignment_streak, add one or reset to zero, write it back, and at
three in a row set boost_generative_sparks and reset the streak. This script
does all of it from the verdict.

    bash core/scripts/program-alignment-record.sh --goal g-1-01 --aligned false --note "..."

Slots written (working memory, via wm-set.sh):
  program_misalignment_streak  0 on an aligned verdict; +1 on a misaligned one,
                               back to 0 once it reaches --threshold (default 3)
  boost_generative_sparks      true when the streak reaches --threshold; the
                               spark phase is its consumer and clears it
A missing streak slot (wm-read prints null) counts as 0. An unreadable one is
NOT treated as 0: the streak is left alone and the summary says why, since a
guessed zero would silently restart the count (rb-353).

The board post failing does not stop the streak update, and the reverse; each
is reported in the printed JSON summary. Always exits 0. --dry-run computes
everything and writes nothing.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STREAK = "program_misalignment_streak"
BOOST = "boost_generative_sparks"
DEFAULT_THRESHOLD = 3


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def parse_bool(text):
    t = str(text).strip().lower()
    if t in ("true", "yes", "1", "aligned"):
        return True
    if t in ("false", "no", "0", "misaligned"):
        return False
    raise argparse.ArgumentTypeError("--aligned must be true or false, got %r" % text)


def parse_streak(raw):
    """Return the current streak from wm-read output, or raise ValueError."""
    val = json.loads(raw.strip() or "null")
    if val is None:
        return 0
    if isinstance(val, bool):
        raise ValueError("streak slot holds a boolean: %r" % val)
    return int(val)


def next_state(current, aligned, threshold):
    """(new_streak, boost_fired) for one verdict."""
    if aligned:
        return 0, False
    nxt = current + 1
    if nxt >= threshold:
        return 0, True
    return nxt, False


def board_body(goal, aligned, note):
    note = " ".join(str(note).split())
    return "goal=%s; aligned=%s; note=%s" % (goal, "true" if aligned else "false", note)


def record(goal, aligned, note, threshold=DEFAULT_THRESHOLD, dry_run=False, run=default_run):
    out = {"goal": goal, "aligned": aligned, "dry_run": dry_run}
    body = board_body(goal, aligned, note)

    if dry_run:
        out["board"] = {"would_post": body}
    else:
        rc, so, se = run(_bash("core/scripts/board-post.sh", "--channel", "findings",
                               "--type", "finding", "--tags", "program-alignment"), body)
        out["board"] = ({"posted": True, "id": so.strip()} if rc == 0 else
                        {"posted": False, "error": (se or so).strip()[-200:]})

    if aligned:
        current = None              # an aligned verdict resets without reading
    else:
        rc, so, se = run(_bash("core/scripts/wm-read.sh", STREAK, "--json"))
        try:
            if rc != 0:
                raise ValueError((se or so).strip()[-200:] or "wm-read rc %d" % rc)
            current = parse_streak(so)
        except ValueError as exc:
            out["streak"] = {"updated": False, "error": "unreadable streak: %s" % exc}
            return out
    new, boost = next_state(current or 0, aligned, threshold)
    out["streak"] = {"before": current, "after": new}
    out["boost_fired"] = boost

    if dry_run:
        return out
    writes = []
    if boost:
        writes.append((BOOST, "true"))
    writes.append((STREAK, str(new)))
    errors = []
    for slot, value in writes:
        rc, so, se = run(_bash("core/scripts/wm-set.sh", slot), value)
        if rc != 0:
            errors.append("%s: %s" % (slot, (se or so).strip()[-200:] or "rc %d" % rc))
    out["streak"]["updated"] = not errors
    if errors:
        out["streak"]["errors"] = errors
    return out


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True, help="the top-ranked goal id the verdict is about")
    ap.add_argument("--aligned", required=True, type=parse_bool)
    ap.add_argument("--note", default="", help="brief justification or dissent")
    ap.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print(json.dumps(record(args.goal, args.aligned, args.note, max(1, args.threshold),
                            args.dry_run, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
