#!/usr/bin/env python3
"""tree-series-cap-plan — measure an append-only tree series node against the Read cap
and, when it is over the high mark, name the oldest `### ` entries to archive.

An append-only series (one `### ` entry per pass, newest last) re-crosses any cap
it is split under, so /fresh-eyes-tree runs a standing cap step on every pass:
measure the node with the canonical estimator, and when it is over 70% of the
~25k-token cap, archive its OLDEST whole `### ` blocks until it is back under
50%, keeping the newest 2-3 entries (a 70/50 hysteresis band, so it does not
thrash). The skill had the model measure with an inline `py -3 -c` and then pick
the entries by counting characters. This command does both, and writes nothing:
the move itself stays a `/tree edit` (or `/tree split-overcap` when the node is
already too big to Read whole).

THE NUMBERS ARE READ, NEVER HARDCODED: CHARS_PER_TOKEN from core/scripts/tree.py
and distill_token_cap from core/config/tree.yaml, through tree_shape_fork's
load_thresholds, which carries their provenance. Tokens are characters over
CHARS_PER_TOKEN, the measure the skill names (bytes are not tokens; guard-1478).

OUTPUT: one VERDICT line (`under` | `archive` | `split-overcap` | `cannot-reach-low`)
with the measurement, then, for `archive`, the entries to move, oldest first, and
the share left. `split-overcap` means the node is over the Read cap itself, so it
cannot be hand-edited whole. `cannot-reach-low` means the newest entries that
must stay already exceed the low mark.

Exit: 0 a verdict was printed; 2 usage (no file, a directory); 3 the thresholds
could not be read, so nothing is judged.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

ENTRY_RE = re.compile(r"^### ")


def split_entries(text):
    """(preamble, [entry, ...]) where each entry is a whole `### ` block with its
    trailing newline kept, so the pieces join back into the original text."""
    lines = text.splitlines(keepends=True)
    preamble, entries = [], []
    for line in lines:
        if ENTRY_RE.match(line):
            entries.append([line])
        elif entries:
            entries[-1].append(line)
        else:
            preamble.append(line)
    return "".join(preamble), ["".join(e) for e in entries]


def plan(text, cpt, cap, high=70.0, low=50.0, keep=3):
    """The verdict dict for one node text. Pure: no I/O."""
    chars = len(text)
    pct = 100.0 * chars / cpt / cap
    out = {"chars": chars, "tokens": int(chars / cpt), "pct_of_cap": round(pct, 1),
           "high": high, "low": low, "keep_newest": keep}
    if pct > 100.0:
        out["verdict"] = "split-overcap"
        return out
    if pct <= high:
        out["verdict"] = "under"
        return out
    preamble, entries = split_entries(text)
    movable = entries[:max(0, len(entries) - keep)]
    target_chars = low / 100.0 * cpt * cap
    moved, left = [], chars
    for e in movable:
        if left <= target_chars:
            break
        moved.append(e)
        left -= len(e)
    out["entries"] = len(entries)
    out["pct_after"] = round(100.0 * left / cpt / cap, 1)
    if left > target_chars:
        out["verdict"] = "cannot-reach-low"
        out["move"] = [_describe(e) for e in moved]
        return out
    out["verdict"] = "archive"
    out["move"] = [_describe(e) for e in moved]
    return out


def _describe(entry):
    return {"heading": entry.splitlines()[0].rstrip()[:160], "chars": len(entry)}


def archive_name(stem, today=None):
    d = today or date.today()
    return "%s-archive-%d-H%d" % (stem, d.year, 1 if d.month <= 6 else 2)


def render(path, p):
    head = "VERDICT: %s  chars=%d tokens=%d pct_of_cap=%.1f%% (high %g%%, low %g%%)" % (
        p["verdict"], p["chars"], p["tokens"], p["pct_of_cap"], p["high"], p["low"])
    lines = [head]
    if p["verdict"] == "archive":
        lines.append("Move these %d oldest entries (whole blocks, oldest first) to a dated "
                     "sibling such as %s; %.1f%% stays:" % (
                         len(p["move"]), archive_name(Path(path).stem), p["pct_after"]))
        lines += ["  %6d  %s" % (m["chars"], m["heading"]) for m in p["move"]]
    elif p["verdict"] == "cannot-reach-low":
        lines.append("Archiving every entry but the newest %d leaves %.1f%%: the remaining "
                     "entries are too large; split the node instead." % (
                         p["keep_newest"], p["pct_after"]))
    elif p["verdict"] == "split-overcap":
        lines.append("Over the Read cap itself: do not hand-edit it; use /tree split-overcap.")
    return "\n".join(lines)


def _resolve(arg):
    if arg.startswith(("world/", "meta/")):
        from _paths import resolve_file_path
        return Path(resolve_file_path(arg))
    return Path(arg)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="tree-series-cap-plan.sh",
        description="Measure an append-only series node against the Read cap and name the "
                    "oldest ### entries to archive when it is over the high mark. Writes nothing.")
    ap.add_argument("node", help="the node's .md file (a world/... path is resolved)")
    ap.add_argument("--high", type=float, default=70.0, help="act above this %% of the cap (70)")
    ap.add_argument("--low", type=float, default=50.0, help="archive down to this %% (50)")
    ap.add_argument("--keep", type=int, default=3, help="newest entries that always stay (3)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not 0 < args.low < args.high <= 100 or args.keep < 0:
        print("tree-series-cap-plan: need 0 < --low < --high <= 100 and --keep >= 0", file=sys.stderr)
        return 2
    try:
        path = _resolve(args.node)
    except RuntimeError as e:
        print("tree-series-cap-plan: %s" % e, file=sys.stderr)
        return 2
    if not path.is_file():
        print("tree-series-cap-plan: not a node file: %s" % path, file=sys.stderr)
        return 2
    from tree_shape_fork import load_thresholds
    th = load_thresholds()
    cpt, cap = th.get("chars_per_token"), th.get("distill_token_cap")
    if not cpt or not cap:
        print("tree-series-cap-plan: thresholds unreadable (%s; %s); nothing judged" % (
            th.get("chars_per_token_source"), th.get("token_cap_source")), file=sys.stderr)
        return 3
    p = plan(path.read_text(encoding="utf-8", errors="replace"), float(cpt), float(cap),
             args.high, args.low, args.keep)
    if args.json:
        p["archive_name"] = archive_name(path.stem)
        print(json.dumps(p, indent=1))
    else:
        print(render(path, p))
    return 0


if __name__ == "__main__":
    sys.exit(main())
