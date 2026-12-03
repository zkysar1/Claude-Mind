#!/usr/bin/env python3
"""Compact the guardrail index to a grouped ID MANIFEST (stdin -> stdout).

WHY THIS EXISTS (g-115-6703). `guardrails-read.sh --summary` emits one line per
guardrail as `guard-NNN: [category] <rule truncated to 80 chars>`. Prime and
worker-loop load it whole on every entry / re-entry. Measured 2026-08-19 (zeta,
a fleet box): 467,777 B over 4,099 records in 324 categories, of which the id+category
PREFIX is 136,901 B (29.3%) and the truncated rule TEXT is 326,589 B (69.8%).

The safety floor those callers actually claim is stated verbatim in
prime/SKILL.md: "every guardrail is present BY ID". That is ID coverage, not
rule-text coverage -- and the two are separable. This transformer keeps 100% of
the ids and drops the rule text, which the SAME callers already re-fetch on
demand via the documented expand path (`guardrails-read.sh --id guard-NNN`, or
`--category <cat>` for a whole lane; prime/SKILL.md, guard-1421).

Measured output: 52,258 B for the same 4,099 records = an 88.8% reduction.

WHAT THIS IS NOT. It is not a ranked slice and it is not a filter: every input
record appears in the output exactly once, and `--assert-total` makes that
checkable rather than assumed. guard-841 forbids substituting a ranked subset
for the 100%-coverage index; nothing here drops a record, so that prohibition is
respected rather than worked around. Per-line compression is separately
EXHAUSTED (the rule text is already truncated at exactly 80: p50 = p90 = max =
80), so the only remaining lever was count-driven -- see the goal record.

FAIL LOUD, NEVER SILENTLY THIN. An unparseable input line is an error, not a
skipped record: silently dropping one would breach the very id-coverage floor
this script exists to preserve, and would look identical to a clean run.

IDS ARE WRITTEN WITHOUT THEIR SHARED PREFIX (g-115-15274). Measured 2026-11-18
(alpha, desktop-host): the manifest had grown to 121,719 B over 7,430 records
in 584 categories, 48.7k estimated tokens against the 40k budget below. Every one
of the 7,430 ids opens with the same six bytes, `guard-`, so those bytes carry no
information: 44,580 B of the 95,125 B of category rows. Each id is now emitted as
the text after that prefix, under one legend line that states the convention, and
the same corpus renders at 77,437 B (31.0k estimated tokens). This is the same
move as dropping the rule text (drop a dimension, never a record): every record
still appears exactly once and its full id is recovered by putting the prefix
back. Only an id of the shape prefix-plus-digits is shortened; any other id is
emitted unchanged, so a bare number always means one thing. Collapsing runs
of consecutive ids into ranges was measured too and rejected: it saves 2.8 KB
more and makes a row harder to read. Growth stays count-driven, at about 5 B per
new rule instead of 11.
"""
import argparse
import collections
import json
import re
import sys

# : prime's guardrail-index store-load budget, enforced at EMIT time.
# 40k tokens is the budget prime/SKILL.md Phase 2 item 3 states; conversion at
# the MEASURED 2.5 B/token ID-dense floor (self.md rule, guard-1478 class) so
# the token estimate is an UPPER bound and the warning fires EARLY, never late.
# WARN, never refuse: an absent index is strictly worse than an oversized one
# (the  lesson — a refusal here would hand prime NO index at all).
# The paired verify-learning check (Section 4T) is the fail-level layer. The
# first breach of this budget reached 3.2x over, silently, because the budget
# lived in prose with no gate — that is the shape this constant retires.
BUDGET_TOKENS = 40_000
ID_DENSE_BYTES_PER_TOKEN = 2.5

# --critical-only closes its payload with this pointer, so a reader who sees only
# the core knows the rest of the corpus exists and where to expand it.
CRITICAL_ONLY_FOOTER = (
    "(CRITICAL core only. Every other rule is in the full id index: "
    "bash core/scripts/guardrail-manifest.sh. Expand one rule: "
    "bash core/scripts/guardrails-read.sh --id <id>.)\n"
)

# --session-delta (2026-12-01, the worker light prime). A session's first call prints
# the default payload and records every id in the session's ledger (session_seen.py).
# Each later call prints the CRITICAL core again, in full (a compaction may have removed
# it, and nothing here can see one), then only the rules added since the ledger was
# written, then a line naming how many were left out and where the whole index is.
# Nothing is dropped silently, which is the failure rb-5445 names for a slice.
SESSION_DELTA_KIND = "guardrails"
DELTA_NEW_HEADER = (
    "=== Guardrails added since this session first read the whole id index ({first}Z): "
    "{n}. A bare number is an id written without its \"guard-\" prefix, so 4521 is "
    "guard-4521. ===\n"
)
DELTA_FOOTER = (
    "(The other {m} active rules were in the whole id index this session read at {first}Z "
    "and are not repeated. The whole index again: bash core/scripts/guardrail-manifest.sh. "
    "Expand one rule: bash core/scripts/guardrails-read.sh --id <id>; a category: "
    "--category <category>.)\n"
)
DELTA_NONE = (
    "(No guardrail was added since this session first read the whole id index at {first}Z; "
    "its {m} active rules are not repeated. The whole index again: bash "
    "core/scripts/guardrail-manifest.sh. Expand one rule: bash core/scripts/guardrails-read.sh "
    "--id <id>; a category: --category <category>.)\n"
)

# `guard-001: [category] rule text`  — the colon is optional so the parser does
# not hinge on a punctuation detail of the emitter it does not own.
LINE_RE = re.compile(r"^(\S+?):?\s+\[([^\]]+)\]\s*(.*)$")

# : the prefix every guardrail id shares. A row lists each id as the
# text after it; ID_LEGEND, printed once above the rows, says so.
ID_PREFIX = "guard-"
ID_LEGEND = (
    "=== Guardrail id index: every active rule, grouped by category. A bare "
    "number is an id written without its \"guard-\" prefix, so 4521 is "
    "guard-4521; any other entry is a full id. Expand one rule: "
    "guardrails-read.sh --id guard-<number>; a whole category: "
    "guardrails-read.sh --category <category>. ===\n"
)


def short_id(gid):
    """The id as a row lists it: the digits after ID_PREFIX.

    Only an id of the exact shape prefix-plus-digits is shortened. Any other id
    is returned unchanged, so the reader's rule stays exact (a bare number N is
    guard-N, anything else is already a full id) and no id is ever rewritten
    into something the expand path cannot resolve."""
    rest = gid[len(ID_PREFIX):]
    if gid.startswith(ID_PREFIX) and rest.isascii() and rest.isdigit():
        return rest
    return gid


def build(lines):
    """Return (manifest_text, record_count, category_count, bad_lines, continuations).

    `--summary` is documented as one line per guardrail, and IS NOT: a rule whose
    text contains an embedded newline wraps onto extra lines. Measured 2026-08-19:
    3 of 4,102 lines (guard-900, guard-4031, guard-4149). A line-based consumer
    that skips non-matching lines mis-counts silently; one that errors on them
    refuses a healthy corpus. Neither is right -- a continuation carries no id, so
    it is attached to the record above it and COUNTED, never dropped and never fatal.

    A non-matching line with NO record above it is still fatal: there is nothing to
    attach it to, so it is genuine garbage rather than a wrap.
    """
    cats = collections.OrderedDict()
    bad = []
    count = 0
    continuations = 0
    seen_any = False
    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        m = LINE_RE.match(line)
        if not m:
            if seen_any:
                # Wrapped rule text. The id lives on the first line, which is
                # already recorded, so id coverage is unaffected.
                continuations += 1
            else:
                bad.append(line[:120])
            continue
        gid, cat = m.group(1).rstrip(":"), m.group(2)
        cats.setdefault(cat, []).append(gid)
        count += 1
        seen_any = True
    parts = []
    for cat in sorted(cats):
        ids = cats[cat]
        parts.append("[{}] ({}) {}".format(
            cat, len(ids), " ".join(short_id(i) for i in ids)))
    text = "\n".join(parts) + ("\n" if parts else "")
    return text, count, len(cats), bad, continuations


def render_critical(path):
    """(section_text, n) for the CRITICAL always-load core, or ("", 0).

    g-115-6965: the id manifest realizes the coverage floor but loads NO rule
    text — including for the CRITICAL tier, whose admission rule (see
    prime-store-load-budget.md) is precisely that the trigger zone is NOT
    self-announcing, so the expand-on-demand path cannot cover it. This
    section prepends those few rules IN FULL (guard-1421 honest mode:
    "fewer entries read whole").

    DEGRADES, NEVER REFUSES — the asymmetry with build() is deliberate: the
    refusal there guards the id-coverage floor; this section is additive, and
    its absence is exactly yesterday's behavior. Any failure warns on stderr
    and returns empty. The CRITICAL ids also remain in the id manifest below,
    so --assert-total semantics are untouched.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            recs = json.load(fh)
        assert isinstance(recs, list)
        recs = [r for r in recs if isinstance(r, dict)]
    except Exception as e:
        sys.stderr.write(
            "[guardrail-manifest] WARN: CRITICAL section unavailable ({}: {}) "
            "— emitting the id manifest without it (yesterday's shape, not a "
            "coverage loss).\n".format(type(e).__name__, e))
        return "", 0
    if not recs:
        return "", 0
    parts = [
        "=== CRITICAL guardrails ({}) — the always-load core: harm outlives "
        "the loop AND the trigger zone is not self-announcing. Read in full; "
        "these are the rules expansion-on-demand cannot save you from: "
        "===".format(len(recs))
    ]
    for rec in sorted(recs, key=lambda r: str(r.get("id") or "")):
        parts.append("{} [{}]:".format(rec.get("id", "?"),
                                       rec.get("category", "?")))
        parts.append(str(rec.get("rule") or "(no rule)"))
        parts.append("")
    return "\n".join(parts) + "\n", len(recs)


def session_delta(lines, crit_text, full_text):
    """(text, ledger path, ledger update or None) for --session-delta.

    The default payload when the session has no ledger yet, when there is no session
    to key on, or when the ledger module cannot load: more output, never less. The
    caller writes the update after printing."""
    default = crit_text + ID_LEGEND + full_text
    try:
        import session_seen
        ledger = session_seen.ledger_path(SESSION_DELTA_KIND)
        prior = session_seen.read_ledger(ledger)
    except Exception as e:  # noqa: BLE001 -- the delta is an economy, never a gate
        sys.stderr.write("[guardrail-manifest] WARN: session ledger unavailable ({}: {}); "
                         "printing the whole id index.\n".format(type(e).__name__, e))
        return default, None, None
    current = []
    for raw in lines:
        m = LINE_RE.match(raw.rstrip("\n"))
        if m:
            current.append((m.group(1).rstrip(":"), raw))
    ids = {gid for gid, _ in current}
    if ledger is None:
        sys.stderr.write("[guardrail-manifest] --session-delta: no session folder to key on; "
                         "printing the whole id index.\n")
        return default, None, None
    if prior is None:
        return default, ledger, (ids, session_seen.now_utc())
    seen, first = prior
    new = [raw for gid, raw in current if gid not in seen]
    kept = len(ids & seen)
    if new:
        body = (DELTA_NEW_HEADER.format(first=first, n=len(new)) + build(new)[0]
                + DELTA_FOOTER.format(m=kept, first=first))
    else:
        body = DELTA_NONE.format(m=kept, first=first)
    return crit_text + body, ledger, (seen | ids, first)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--assert-total",
        type=int,
        default=None,
        help="expected record count; exit 2 if the manifest does not cover exactly this many",
    )
    ap.add_argument(
        "--stats",
        action="store_true",
        help="emit a trailing coverage line to STDERR (never stdout, so callers can consume stdout verbatim)",
    )
    ap.add_argument(
        "--critical-json-file",
        default=None,
        help="JSON array of full CRITICAL records; rendered whole ABOVE the id "
             "manifest (additive — failures degrade to no section, never refuse)",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument(
        "--critical-only",
        action="store_true",
        help="emit ONLY the CRITICAL always-load core, without the id manifest: "
             "for a call site that needs the always-on rules and not the "
             "whole-corpus index, so its cost does not grow with the corpus "
             "(the post-compaction re-prime of an observer session, g-115-6125). "
             "REFUSES when the core is empty or unavailable",
    )
    mode.add_argument(
        "--session-delta",
        action="store_true",
        help="the worker light prime's re-entry read: the default payload once per "
             "session, then the CRITICAL core plus only the rules added since "
             "(ledger: session_seen.py)",
    )
    args = ap.parse_args()

    lines = sys.stdin.read().splitlines()
    text, count, ncats, bad, continuations = build(lines)

    if bad:
        sys.stderr.write(
            "[guardrail-manifest] REFUSING: {} leading unparseable line(s) with no record above "
            "them to attach to; a dropped record would breach the 100%% id-coverage floor this "
            "script exists to preserve. First: {!r}\n".format(len(bad), bad[0])
        )
        return 2

    if count == 0:
        sys.stderr.write(
            "[guardrail-manifest] REFUSING: zero records parsed from stdin. An empty manifest "
            "is indistinguishable from a healthy one downstream, so this is an error, not a clean run.\n"
        )
        return 2

    if args.assert_total is not None and count != args.assert_total:
        sys.stderr.write(
            "[guardrail-manifest] COVERAGE MISMATCH: manifest covers {} record(s), expected {}.\n".format(
                count, args.assert_total
            )
        )
        return 2

    crit_text, crit_n = ("", 0)
    if args.critical_json_file:
        crit_text, crit_n = render_critical(args.critical_json_file)
    ledger, ledger_update = None, None
    if args.session_delta:
        text, ledger, ledger_update = session_delta(lines, crit_text, text)
    elif args.critical_only:
        # The asymmetry with the default path is deliberate: there the section is
        # additive and its absence is yesterday's manifest; here it IS the whole
        # payload, and an empty payload reads as "no CRITICAL rules" ().
        # The coverage checks above still ran, so this mode cannot hide a thin corpus.
        if not crit_text:
            sys.stderr.write(
                "[guardrail-manifest] REFUSING --critical-only: there is no CRITICAL "
                "section to emit (the fetch failed or returned no records; see any "
                "warning above). Nothing was emitted.\n"
            )
            return 2
        text = crit_text + CRITICAL_ONLY_FOOTER
    else:
        # The legend sits directly above the rows it explains, below the
        # CRITICAL section, whose ids are written in full.
        text = crit_text + ID_LEGEND + text

    # Budget accounting covers the WHOLE emitted payload, critical section
    # included — prime pays for every byte on stdout, not just the rollup.
    nbytes = len(text.encode("utf-8"))
    est_tokens = int(nbytes / ID_DENSE_BYTES_PER_TOKEN)
    if est_tokens > BUDGET_TOKENS:
        # Bytes AND est-tokens AND the record-count denominator together — a
        # token estimate without its denominator is the guard-2529/guard-2129
        # failure (nothing to sanity-check the conversion against).
        sys.stderr.write(
            "[guardrail-manifest] BUDGET BREACH: {} bytes ~= {} est tokens at the "
            "{} B/token ID-dense floor, over prime's {}-token budget ({} records / "
            "{} categories). Every session start of every agent pays this load. "
            "Retire or consolidate guardrails, or re-derive the budget deliberately "
            "— the first breach reached 3.2x over in silence (g-115-6893).\n".format(
                nbytes, est_tokens, ID_DENSE_BYTES_PER_TOKEN, BUDGET_TOKENS,
                count, ncats
            )
        )
    sys.stdout.write(text)
    if args.stats:
        sys.stderr.write(
            "[guardrail-manifest] {} records / {} categories / {} bytes (~{} est "
            "tokens of a {}-token budget) / {} wrapped-text continuation line(s) "
            "folded / {} CRITICAL rule(s) in full (100% id coverage; expand rule "
            "text with guardrails-read.sh --id <id> or --category <cat>)\n".format(
                count, ncats, nbytes, est_tokens, BUDGET_TOKENS, continuations,
                crit_n
            )
        )
    if ledger_update is not None:
        sys.stdout.flush()  # printed first, so a failed print never records the rules as seen
        import session_seen
        session_seen.write_ledger(ledger, *ledger_update)
    return 0


if __name__ == "__main__":
    sys.exit(main())
