#!/usr/bin/env python3
"""goal-owner-census.py — component-owner census before filing (gap-132, ).

Problem: "what already owns X?" is answered by whichever query the filer happens
to write, and each way of writing it is too narrow in a different way:

 1. ONE SPELLING (gap-132's first encounter, g-115-3776: one defect filed five
    times in 13 days by four agents, each title carrying a recognisable form of the
    same token). A code symbol is kebab-case in one goal, snake_case in another and
    prose in a third; a query on one spelling sees only the owners who chose it.
    The census queries EVERY spelling (spelling_variants) and prints how many goals
    name each one, so a rarely-used spelling is visible rather than absent.

 2. TITLE ONLY. The duplication gate that refuses a filing reads descriptions
    (g-115-5200), so a probe that reads titles is narrower than the refusal and
    differently-worded siblings look novel. Measured on gap-132's second
    encounter (zeta, 2026-09-12): four --title-contains probes found NONE of six
    goals about one gate; one regex on the literal script name, over title,
    description and outcome_note of 2,995 goals, found all six. The census
    searches title AND description on the server, then counts the term in all
    four FIELDS of every goal it pooled (the two notes are where a goal's CURRENT
    state lives); --deep fetches the whole live queue so a note-only mention is
    found too.

 3. A CONFLICT HAS NO SYMBOL (gap-132's third encounter: echo, cc-03, 2026-10-19,
    g-375-20 i296). The subject was a precedence gap between two lanes. A dedup
    that named BOTH lanes found no owner, and the duplication gate refused on 23
    structural neighbours that shared one file path and generic words without
    naming the owner, g-115-5748 (pending since 2026-08-10), which pairs ONE lane
    with a different directive. It surfaced only on a title-and-description search
    by mechanism words with one party DROPPED. So the census takes several term
    GROUPS and reports, per group, the goals that name it together with anything,
    then the goals that name every group, and ranks owners by how many groups
    they hit.

THE GATE'S NEIGHBOUR LIST (--ids; gap-132's third encounter, g-375-20 i296). A
refusal that lists neighbours does not say which of them share the SUBJECT and
which share a path. Given those ids, the census prints each one's per-group term
counts, so a reader rules the list in or out in one pass instead of opening each
goal by hand (that pass was by hand, for all 23). An id the live queue does not
hold is printed as MISSING, never dropped: an evicted owner and an absent one
look identical otherwise.

    py -3 core/scripts/goal-owner-census.py --symbol widget-sync-gate
    py -3 core/scripts/goal-owner-census.py \
         --words "hoist|index 0|top pick" --words "precedence|collision"
    py -3 core/scripts/goal-owner-census.py --symbol retry-gate.py \
         --ids "g-1-1,g-2-2"

    --symbol S     a code symbol; expands to its spelling variants (kebab, snake,
                   spaced, joined, the stem without an extension, the basename of
                   a path). Repeatable: each is one group.
    --words A|B    mechanism words; the alternates are literal and are NOT
                   expanded. Repeatable: each is one group.
    --ids TEXT     goal ids to rule in or out (every g-N-N in TEXT is taken).
    --deep         fetch the WHOLE live queue in one query (about 2-3 minutes)
                   and scan all four fields of every goal. Use it before
                   concluding that nothing owns a term: the default pass is for
                   sizing and for symbols that a title or description names.
    --corpus PATH  census a supplied corpus ("-" = stdin; the output of
                   `aspirations-query.sh --goal-status ... --full`) instead of
                   querying. All four fields are scanned for EVERY goal in it.
    --limit N      owner rows printed (default 100). The counts above the table
                   always cover every owner; a clipped table says so.

THIS SCRIPT DOES NOT CLASSIFY. File / cite an owner / explicitly no owner stays
with the reader, as in sq013-dedup-probe.py (which scores a relay SUBJECT against
the queue; this lists the owners of a TERM, literally). Exit codes: 0 = the census
ran to completion, whether or not it found owners; 2 = unusable input, or a query
failed. A failed query is never read as "no hits" (guard-2298): the partial
result still prints, flagged INCOMPLETE, and the exit is 2.

WHAT IT CANNOT SEE, printed on every run. (a) The default pass searches title and
description on the server; a goal naming the term only in a note is outside the
pool. --deep and --corpus have no such blind spot. (b) The live queue evicts terminal goals
older than aspirations_eviction.age_days (core/config/aspirations.yaml); they
survive as bare ids (_goal_census.py), so a closed owner older than that cannot be
matched on text. (c) A row with read_from set came from a peer mirror that is
structurally behind its store (g-115-9276): the newest rows are the ones missing.
"""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from _goal_census import TERMINAL_STATUSES
from _runtime_bash import bash_cmd

QUERY_SCRIPT = Path(__file__).resolve().parent / "aspirations-query.sh"

# Where ownership is written. Title and description are what the server can filter
# on, so in the default pass they decide who is POOLED; the two notes are only
# COUNTED on pooled goals (--deep and --corpus pool every goal).
FIELDS = ("title", "description", "progress_note", "outcome_note")
SERVER_FILTERS = ("--title-contains", "--description-contains")

# A needle this short matches most of the queue ("gate", "id"), and a census that
# lists the queue is no census. Refused, never trimmed: a value dropped silently
# shrinks recall without saying so.
MIN_NEEDLE_CHARS = 4
DEFAULT_LIMIT = 100
QUERY_TIMEOUT_SECONDS = 180
# The whole live queue in one query is the one search that reaches a note-only
# mention (the server cannot filter on progress_note or outcome_note). Measured at
# about 2.5 minutes for ~4,200 goals, so it gets its own bound.
DEEP_TIMEOUT_SECONDS = 600
# All nine goal statuses, so one query returns everything. _goal_census knows only
# the terminal ones; test_goal_owner_census pins this against the endpoint's set.
OPEN_STATUSES = ("pending", "in-progress", "blocked", "candidate")
ALL_STATUSES = ",".join(OPEN_STATUSES + tuple(sorted(TERMINAL_STATUSES)))

_EXTENSIONS = (".py", ".sh", ".md", ".yaml", ".yml", ".json", ".jsonl", ".js", ".ts")
# A symbol's words: runs of - _ . whitespace, and a lower/digit -> Upper camel boundary.
_SPLIT_RE = re.compile(r"[-_\s.]+|(?<=[a-z0-9])(?=[A-Z])")
_GOAL_ID_RE = re.compile(r"\bg-\d+-\d+\b")


def _dedupe(values):
    """Order-preserving, case-insensitive; the first spelling seen is kept."""
    seen, out = set(), []
    for value in values:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            out.append(value)
    return out


def spelling_variants(symbol):
    """Pure. Every spelling a code symbol is likely to be written in: verbatim
    first, then a path's basename, the stem without its extension, the stem
    without edge separators, and, when it has two or more words, the kebab, snake,
    spaced and joined forms. The joined form is also the camelCase / PascalCase
    form, because matching is case-insensitive. A single-word symbol is NOT
    reduced to the bare word: "paths" from "_paths.sh" would name half the queue.
    Variants shorter than MIN_NEEDLE_CHARS are dropped."""
    sym = str(symbol or "").strip()
    base = sym.replace("\\", "/").rsplit("/", 1)[-1]
    stem = base
    for ext in _EXTENSIONS:
        if stem.lower().endswith(ext):
            stem = stem[:-len(ext)]
            break
    core = stem.strip("-_ ")
    out = [sym, base, stem]
    words = [w.lower() for w in _SPLIT_RE.split(core) if w]
    if len(words) >= 2:
        out += [core, "-".join(words), "_".join(words), " ".join(words),
                "".join(words)]
    return [v for v in _dedupe(out) if len(v) >= MIN_NEEDLE_CHARS]


def build_groups(symbols, words):
    """Pure. [{"label", "needles"}]: one group per --symbol, then one per --words,
    in the order given. Raises ValueError naming the offending value."""
    groups = []
    for sym in symbols or []:
        needles = spelling_variants(sym)
        if not needles:
            raise ValueError("--symbol %r is under %d characters; it would match "
                             "most of the queue" % (sym, MIN_NEEDLE_CHARS))
        groups.append({"label": str(sym).strip(), "needles": needles})
    for spec in words or []:
        alternates = [a.strip() for a in str(spec).split("|") if a.strip()]
        short = [a for a in alternates if len(a) < MIN_NEEDLE_CHARS]
        if not alternates or short:
            raise ValueError("--words %r: %s" % (
                spec, "alternate(s) %s under %d characters would match most of "
                      "the queue" % (short, MIN_NEEDLE_CHARS)
                      if short else "no alternates"))
        groups.append({"label": "|".join(alternates)[:48],
                       "needles": _dedupe(alternates)})
    return groups


def _text(goal, field):
    value = goal.get(field)
    return value if isinstance(value, str) else ""


def _pattern(needles):
    """One alternation. The leftmost match consumes its span, so overlapping
    spellings of one mention ("_widget_stamp.py" and "widget_stamp") count it once."""
    return re.compile("|".join(re.escape(n) for n in needles), re.IGNORECASE)


def _row(goal, counts):
    status = str(goal.get("status") or "?")
    return {
        "id": goal.get("id") or goal.get("goal_id"),
        "missing": False,
        "status": status,
        "open": status not in TERMINAL_STATUSES,
        "title": str(goal.get("title") or ""),
        "when": str(goal.get("last_modified") or goal.get("created_at") or "")[:10],
        "peer_mirror": bool(goal.get("read_from")),
        "counts": counts,
        "groups_hit": sum(1 for c in counts if any(c.values())),
    }


def _rank(row):
    """Most groups hit first (the goals that name EVERY party are the owners the
    one-party queries miss), then open before closed, then the goals that put the
    term in their title, then total mentions."""
    title_hits = sum(c["title"] for c in row["counts"])
    total_hits = sum(sum(c.values()) for c in row["counts"])
    return (-row["groups_hit"], not row["open"], -title_hits, -total_hits,
            str(row["id"]))


def census(pool, groups, ids=(), unverified=()):
    """Pure. Count first: per-group and per-spelling goal counts, then the owner
    rows ranked, then the requested neighbours in the order given. `unverified`
    are ids whose by-id lookup failed: a neighbour missing from the pool is
    marked so, because an unanswered lookup is not an absence."""
    patterns = [_pattern(g["needles"]) for g in groups]
    rows, lowered, by_id = [], [], {}
    for goal in pool or []:
        if not isinstance(goal, dict):
            continue
        counts = [{f: len(p.findall(_text(goal, f))) for f in FIELDS}
                  for p in patterns]
        row = _row(goal, counts)
        rows.append(row)
        lowered.append(" ".join(_text(goal, f) for f in FIELDS).lower())
        by_id.setdefault(row["id"], row)
    summary = []
    for i, group in enumerate(groups):
        hit = [r for r in rows if any(r["counts"][i].values())]
        summary.append({
            "label": group["label"],
            "goals": len(hit),
            "by_status": dict(Counter(r["status"] for r in hit).most_common()),
            "per_needle": {n: sum(1 for t in lowered if n.lower() in t)
                           for n in group["needles"]},
        })
    return {
        "pool": len(rows),
        "groups": summary,
        "hit_counts": dict(sorted(Counter(r["groups_hit"] for r in rows
                                          if r["groups_hit"]).items(),
                                  reverse=True)),
        "owners": sorted((r for r in rows if r["groups_hit"]), key=_rank),
        "neighbours": [by_id.get(gid) or {"id": gid, "missing": True,
                                          "unverified": gid in unverified}
                       for gid in dict.fromkeys(ids)],
        "peer_mirror_rows": sum(1 for r in rows if r["peer_mirror"]),
    }


def parse_ids(text):
    """Pure. Every goal id in free text, in order, deduplicated."""
    return list(dict.fromkeys(_GOAL_ID_RE.findall(str(text or ""))))


# ── querying ────────────────────────────────────────────────────────────────

def _run_query(*query_args, timeout=QUERY_TIMEOUT_SECONDS):
    """(returncode, stdout, stderr) of one aspirations-query.sh call; returncode
    is None when the call could not be made at all. bash_cmd REFUSES an argument
    Windows would corrupt in transit (quotes, braces); that refusal is a failed
    query here, never a silent empty one."""
    try:
        proc = subprocess.run(bash_cmd(QUERY_SCRIPT, *query_args, "--full"),
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return None, "", "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0])
    return proc.returncode, proc.stdout, proc.stderr


def fetch_pool(groups, ids=(), run=_run_query, deep=False):
    """(pool, report). Title and description are filtered on the server, once per
    spelling, because the endpoint ANDs its filters; `deep` fetches every goal in
    one query instead. Ids the pool lacks are then
    fetched by id so a neighbour with no hits still gets its row. report is
    {"queries": n, "failed": [reason, ...], "unverified_ids": [id, ...]}: an id
    whose by-id query failed. On a box that does not hold the agent queue's
    runner claim the endpoint REFUSES an empty by-id answer rather than call it
    an absence, and the census must not call it one either."""
    pool, failed, queries = {}, [], 0

    def ask(*query_args, **run_kwargs):
        nonlocal queries
        queries += 1
        rc, out, err = run(*query_args, **run_kwargs)
        try:
            records = json.loads(out) if rc == 0 else None
        except json.JSONDecodeError:
            records = None
        if not isinstance(records, list):
            first = (err or out or "").strip().splitlines()[:1]
            failed.append("%s: rc=%s %s" % (" ".join(query_args), rc,
                                            first[0] if first else "no output"))
            return False
        for rec in records:
            if isinstance(rec, dict):
                pool[(rec.get("source"), rec.get("id") or rec.get("goal_id"))] = rec
        return True

    if deep:
        ask("--goal-status", ALL_STATUSES, timeout=DEEP_TIMEOUT_SECONDS)
    else:
        # A leading dash is stripped for the QUERY only: the wrapper refuses a
        # flag-looking value, and the shorter needle can only widen the pool. The
        # counts below still use the needle exactly as given.
        for needle in _dedupe(n.lstrip("-") for g in groups for n in g["needles"]):
            for flag in SERVER_FILTERS:
                ask(flag, needle)
    have = {gid for _, gid in pool}
    unverified = [gid for gid in ids
                  if gid not in have and not ask("--goal-field", "id", gid)]
    return list(pool.values()), {"queries": queries, "failed": failed,
                                 "unverified_ids": unverified}


# ── output ──────────────────────────────────────────────────────────────────

def _counts_text(counts):
    return " ".join("%d[%s]" % (i + 1, " ".join("%s%d" % (f[0].upper(), c[f])
                                                for f in FIELDS))
                    for i, c in enumerate(counts))


def _row_text(row):
    return "%-12s %-11s %-10s %s  %s" % (
        row["id"], row["status"], row["when"], _counts_text(row["counts"]),
        row["title"][:90])


def render(result, scope, limit=DEFAULT_LIMIT):
    """Count-first text: scope, per-group counts, then rows. Never prints a bare
    list: every number a reader needs to size it comes before it."""
    out = list(scope)
    out.append("COUNTS  n[T D P O] = mentions of group n in title, description, "
               "progress_note, outcome_note")
    out.append("")
    for i, g in enumerate(result["groups"], 1):
        out.append("GROUP %d  %s   %d goal(s)   %s" % (
            i, g["label"], g["goals"],
            " | ".join("%s %d" % kv for kv in g["by_status"].items()) or "none"))
        out.append("    goals naming each spelling: %s" % "  ".join(
            "%s=%d" % kv for kv in g["per_needle"].items()))
    if len(result["groups"]) > 1:
        n = len(result["groups"])
        out.append("GOALS BY GROUPS HIT (of %d): %s" % (n, "  ".join(
            "%d hit=%d" % kv for kv in result["hit_counts"].items()) or "none"))
    if result["peer_mirror_rows"]:
        out.append("NOTE  %d pooled row(s) carry read_from: an unverified peer mirror"
                   % result["peer_mirror_rows"])
    owners = result["owners"]
    out.append("")
    out.append("OWNERS  %d goal(s) name a group (%d open, %d closed); ranked by "
               "groups hit, then open before closed, then title hits, then "
               "mentions; showing %d"
               % (len(owners), sum(1 for r in owners if r["open"]),
                  sum(1 for r in owners if not r["open"]),
                  min(len(owners), limit)))
    out.extend(" " + _row_text(r) for r in owners[:limit])
    if len(owners) > limit:
        out.append(" ... %d more owner(s) not printed (--limit %d); the counts "
                   "above cover all of them" % (len(owners) - limit, limit))
    if not owners:
        out.append(" NO GOAL IN SCOPE NAMES THIS. That is not 'no owner': read "
                   "SCOPE above for what was not searched.")
    if result["neighbours"]:
        near = result["neighbours"]
        out.append("")
        out.append("NEIGHBOURS  %d id(s) from --ids, in the order given" % len(near))
        for r in near:
            if r["missing"] and r["unverified"]:
                out.append(" %-12s NOT FOUND, and the absence is UNVERIFIED: its "
                           "by-id query failed (see INCOMPLETE above)" % r["id"])
            elif r["missing"]:
                out.append(" %-12s MISSING from the pool (evicted, or never "
                           "existed): goal-resolve.py %s --recover" % (r["id"], r["id"]))
            else:
                out.append(" %s%s" % (_row_text(r),
                                      "" if r["groups_hit"] else "   <- ZERO"))
        found = [r for r in near if not r["missing"]]
        out.append("neighbours naming no group: %d of %d found; naming at least "
                   "one: %d; missing: %d"
                   % (sum(1 for r in found if not r["groups_hit"]), len(found),
                      sum(1 for r in found if r["groups_hit"]),
                      len(near) - len(found)))
    return "\n".join(out)


def load_corpus(path):
    """The goal records of a supplied corpus. Raises OSError / ValueError."""
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("goals") or data.get("results") or []
    return [g for g in data if isinstance(g, dict)] if isinstance(data, list) else []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--symbol", action="append", default=[], metavar="SYMBOL",
                    help="a code symbol; expands to its spelling variants. "
                         "Repeatable: each is one group.")
    ap.add_argument("--words", action="append", default=[], metavar="A|B|C",
                    help="mechanism words, alternates literal. Repeatable: each "
                         "is one group.")
    ap.add_argument("--ids", default="",
                    help="goal ids to rule in or out (e.g. a duplication gate's "
                         "matched_goal_ids); every g-N-N in the text is taken.")
    ap.add_argument("--deep", action="store_true",
                    help="fetch the whole live queue in one query (about 2-3 "
                         "minutes) and scan all four fields of every goal.")
    ap.add_argument("--corpus", default=None, metavar="PATH",
                    help="census this goal corpus (JSON; '-' = stdin) instead of "
                         "querying; all four fields are scanned for every goal.")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")   # titles carry any character

    try:
        groups = build_groups(args.symbol, args.words)
    except ValueError as exc:
        print("goal-owner-census: %s" % exc, file=sys.stderr)
        return 2
    if not groups:
        print("goal-owner-census: pass at least one --symbol or --words.",
              file=sys.stderr)
        return 2
    if args.deep and args.corpus:
        print("goal-owner-census: --deep fetches the queue itself and --corpus "
              "supplies one; pass only one of them.", file=sys.stderr)
        return 2
    ids = parse_ids(args.ids)

    report = {"queries": 0, "failed": [], "unverified_ids": []}
    if args.corpus:
        try:
            pool = load_corpus(args.corpus)
        except (OSError, ValueError) as exc:
            print("goal-owner-census: --corpus %s unreadable (%s); refusing to "
                  "report anything." % (args.corpus, exc), file=sys.stderr)
            return 2
        if not pool:
            print("goal-owner-census: --corpus parsed to ZERO goals; refusing to "
                  "report a clean census (guard-2298).", file=sys.stderr)
            return 2
        scope = ["CENSUS  pool=%d goal(s) from the supplied corpus; all four "
                 "fields scanned for every goal" % len(pool)]
    else:
        pool, report = fetch_pool(groups, ids, deep=args.deep)
        ok = report["queries"] - len(report["failed"])
        scope = ["CENSUS  pool=%d goal(s); %d quer%s ok, %d failed"
                 % (len(pool), ok, "y" if ok == 1 else "ies",
                    len(report["failed"]))]
        scope.append(
            "SCOPE  the whole live queue was fetched; all four fields are "
            "scanned for every goal." if args.deep else
            "SCOPE  title and description are searched on the server, once per "
            "spelling; a goal naming the term ONLY in a note is outside the pool "
            "(all four fields are counted on every pooled goal). --deep searches "
            "every field of every live goal in one query, about 2-3 minutes: run "
            "it before concluding that nothing owns the term.")
    scope.append("SCOPE  live queue only: a terminal goal older than "
                 "aspirations_eviction.age_days (core/config/aspirations.yaml) is "
                 "evicted and survives as a bare id, so a closed owner older than "
                 "that cannot be matched on text.")
    scope.append("SCOPE  agent-queue rows read on a box that does not hold that "
                 "agent's runner claim come from a mirror structurally behind its "
                 "store: the NEWEST rows are the ones missing, and a returned row "
                 "carries read_from (g-115-9276). A zero here does not cover them.")
    for reason in report["failed"]:
        scope.append("INCOMPLETE  query failed, so its goals are NOT in this "
                     "census: " + reason)

    print(render(census(pool, groups, ids, report["unverified_ids"]), scope,
                 args.limit))
    return 2 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
