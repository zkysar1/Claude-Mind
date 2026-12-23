#!/usr/bin/env python3
"""Write consolidation's journal entry and working-memory archive.

aspirations-consolidate Steps 3-4 (and their fast-path copy in
core/config/consolidation-housekeeping.md) had the model read the
sensory_buffer slot, fill a nine-field "## Consolidation" template by hand
("with zeros for empty fields"), read the WHOLE working memory into context,
and write an archive of it to the journal with no named writer. Five of the
nine fields had no step that computed them, so the zeros were invented.

This script does the bookkeeping and leaves the model only what it knows:

  consolidation-journal.sh --tier lean|full [--reason "..."]
                           [--encoded N --discarded N --flagged N]
                           [--articles key1,key2]

It reads working memory ONCE through `wm-read.sh --json` and appends two
blocks to today's journal day file, agents/<agent>/journal/YYYY/MM/YYYY-MM-DD.md
(the path journal-append.sh writes):

  ## Consolidation — <date> <HH:MM>
  Observations processed: <len(sensory_buffer)>          from working memory
  Encoded to long-term: <N>                              --encoded
  Discarded: <N>                                         --discarded
  Flagged for review: <N>                                --flagged
  Judgment quality: <T> conclusions, <W> wrong           conclusions slot
  Articles updated: [<keys>]                             --articles
  Triage: <tier> — <reason>                              --tier, --reason

  ## Working Memory Archive — <date> <HH:MM>
  - <key>: <N items | N keys | null | scalar value>      one line per key

On the lean tier Steps 0-2.8 did not run, so an encoding count not passed is
0 (a fact, not a default). On the full tier a count or the article list not
passed prints `n/a`: no store holds it, and a zero would be invented. The old
"Context gaps detected" line is dropped: no consolidation step computes a
session's context gaps. The archive lists key names with item counts and
scalar values, never slot bodies; slot_meta is left out (wm.py metadata).

The day file is the narrative half of the journal pair; conventions/journal.md
has it written by the caller (no wrapper writes a free block), so this script
appends to it and never rewrites it. The heading carries the minute so two
consolidations on one day do not share a heading (git-merge-journal-md.py
refuses to union same-heading divergences).

stdout is one JSON object: the counts written, the path, and `carry`, the
working-memory values later consolidation steps read after Step 5's reset:
`counted_goals_this_session` (loop_state; Step 8.65's --goal-ids) and
`known_blockers` (the handoff's known_blockers_active).

Exit 0 written and read back; 2 working memory unreadable or not a working
memory (nothing written); 3 a block missing when the day file is read back.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

SCALAR_MAX = 120
SKIP_KEYS = {"slot_meta"}


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


class Unreadable(Exception):
    pass


def read_wm(run):
    rc, so, se = run(_bash("core/scripts/wm-read.sh", "--json"))
    if rc != 0:
        raise Unreadable("wm-read.sh: %s" % ((se or so).strip()[-200:] or "rc %d" % rc))
    try:
        wm = json.loads(so.strip() or "null")
    except ValueError as exc:
        raise Unreadable("wm-read.sh: not JSON (%s)" % exc)
    # `{}` is the endpoint's answer for a missing working-memory file.
    if not isinstance(wm, dict) or not isinstance(wm.get("slots"), dict):
        raise Unreadable("wm-read.sh: no working memory (no `slots` mapping)")
    return wm


def _list_slot(slots, name):
    val = slots.get(name)
    if val is None:
        return []
    if not isinstance(val, list):
        raise Unreadable("slot %s holds a %s, not a list" % (name, type(val).__name__))
    return val


def describe(val):
    if val is None:
        return "null"
    if isinstance(val, list):
        return "%d item%s" % (len(val), "" if len(val) == 1 else "s")
    if isinstance(val, dict):
        return "%d key%s" % (len(val), "" if len(val) == 1 else "s")
    text = re.sub(r"\s+", " ", str(val)).strip()
    return text if len(text) <= SCALAR_MAX else text[:SCALAR_MAX - 1] + "…"


def count_field(passed, tier):
    if passed is not None:
        return str(passed)
    return "0" if tier == "lean" else "n/a"


def articles_field(passed):
    if passed is None:
        return "n/a"
    keys = [k.strip() for k in passed.split(",") if k.strip()]
    return "[%s]" % ", ".join(keys)


def build_blocks(wm, args, now):
    slots = wm["slots"]
    sensory = _list_slot(slots, "sensory_buffer")
    conclusions = [c for c in _list_slot(slots, "conclusions") if isinstance(c, dict)]
    wrong = sum(1 for c in conclusions if c.get("outcome") == "wrong")
    stamp = now.strftime("%Y-%m-%d %H:%M")
    reason = re.sub(r"\s+", " ", args.reason or "").strip()
    fields = {
        "observations": len(sensory),
        "encoded": count_field(args.encoded, args.tier),
        "discarded": count_field(args.discarded, args.tier),
        "flagged": count_field(args.flagged, args.tier),
        "conclusions": len(conclusions),
        "wrong": wrong,
        "articles": articles_field(args.articles),
    }
    consolidation = [
        "## Consolidation — %s" % stamp,
        "Observations processed: %d" % fields["observations"],
        "Encoded to long-term: %s" % fields["encoded"],
        "Discarded: %s" % fields["discarded"],
        "Flagged for review: %s" % fields["flagged"],
        "Judgment quality: %d conclusions, %d wrong" % (fields["conclusions"], wrong),
        "Articles updated: %s" % fields["articles"],
        "Triage: %s%s" % (args.tier, " — " + reason if reason else ""),
    ]
    archive = ["## Working Memory Archive — %s" % stamp]
    for key in sorted(k for k in wm if k != "slots" and k not in SKIP_KEYS):
        archive.append("- %s: %s" % (key, describe(wm[key])))
    for key in sorted(slots):
        archive.append("- slots.%s: %s" % (key, describe(slots[key])))
    loop_state = slots.get("loop_state") if isinstance(slots.get("loop_state"), dict) else {}
    carry = {
        "counted_goals_this_session": loop_state.get("counted_goals_this_session") or [],
        "known_blockers": slots.get("known_blockers") or [],
    }
    return consolidation, archive, fields, carry


def journal_path(agent_dir, now):
    return Path(agent_dir) / "journal" / now.strftime("%Y") / now.strftime("%m") / ("%s.md" % now.strftime("%Y-%m-%d"))


def resolve_agent_dir():
    from _paths import AGENT_DIR
    if AGENT_DIR is None:
        raise Unreadable("no agent bound (MIND_AGENT unset)")
    return AGENT_DIR


def main(argv=None, run=None, now=None, agent_dir=None):
    run = run or default_run
    now = now or datetime.now()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tier", required=True, choices=("lean", "full"))
    ap.add_argument("--reason", default="")
    ap.add_argument("--encoded", type=int)
    ap.add_argument("--discarded", type=int)
    ap.add_argument("--flagged", type=int)
    ap.add_argument("--articles", help="comma-separated node keys; omit for n/a, pass '' for none")
    args = ap.parse_args(argv)

    try:
        agent_dir = agent_dir or resolve_agent_dir()
        wm = read_wm(run)
        consolidation, archive, fields, carry = build_blocks(wm, args, now)
    except Unreadable as exc:
        print("[consolidation-journal] %s — nothing written" % exc, file=sys.stderr)
        return 2

    path = journal_path(agent_dir, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n" + "\n".join(consolidation) + "\n\n" + "\n".join(archive) + "\n")

    text = path.read_text(encoding="utf-8")
    missing = [b[0] for b in (consolidation, archive) if "\n".join(b) not in text]
    out = {"journal_file": str(path), "tier": args.tier, "fields": fields,
           "archived_keys": len(archive) - 1, "carry": carry}
    if missing:
        out["missing_on_read_back"] = missing
        print(json.dumps(out, ensure_ascii=False))
        print("[consolidation-journal] read-back missed: %s" % "; ".join(missing), file=sys.stderr)
        return 3
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
