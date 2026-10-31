#!/usr/bin/env python3
"""closed-against-own-note-check.py — REPORT-ONLY detector ().

Flags TERMINAL goals whose own outcome_note/progress_note asserts they are NOT done.
No apply path: a wrong reopen is cheap, a wrong auto-close is not, and reopening a
noted goal drops it straight into the completed-not-closed population. Classifier and
its rationale: core/scripts/closed_against_own_note.py.

ALWAYS PRINTS THE DENOMINATOR (guard-2298, and the goal spec asks for it by name): the
scanned count, the how-many-carry-a-note count, and the flagged count, per status. A
flagged count without its denominator cannot distinguish a clean store from a query
that returned nothing.

DISPOSITION MEMORY (g-115-11252, the pair-audit seam of g-115-9438). A flag an adjudicator
has settled would otherwise be re-derived from scratch on every run, and writing the verdict
into the goal's own note makes it worse: the note is what this script scans, so the verdict
quotes the marker it dismisses and adds hits (guard-4649). The verdict lives in the goal's
structured `closure_stands` field instead, a {marker-label: reason} dict:
  aspirations-update-goal.sh --source world <goal-id> closure_stands '{"reopened": "<why>"}'
or, for a one-off, `--known <goal-id>,...`. Either way the row stays REPORTED and counted in
`flagged`, tagged `[adjudicated: ...]` or `[known]`, and only leaves the `novel` count. A
disposition covers the labels it names (a different label on the same goal stays novel) and
adjudicates the closure that exists when it is written: clear it (`closure_stands null`) if
the goal is reopened and closed again. Unusable entries are named on stderr, never dropped
silently. The close-time gate never reads any of this: it imports the classifier, not this
report layer.

FIELD PRECEDENCE (g-115-9150). The rule is FIELD_PRECEDENCE_RULE in closed_against_own_note.py,
the same sentence completed-not-closed-slate.sh prints; --help and the JSON result carry it.
A not-done marker found only in a progress_note scores low when nothing was written after the
close, because the outcome_note is then the newer field. Such a row that falls below the
requested tier is NAMED on a `precedence:` line (and in `precedence_reconciled` under --json),
never dropped silently, and `--min-confidence low` lists it. When something was written after
the close the flag keeps its tier: the progress_note may hold the newer word.

DISCRIMINATORS (g-115-13416). Precedence cannot place a progress_note once anything was written
after the close, so four narrower rules read the note instead (closed_against_own_note.py, the
DISCRIMINATORS block): a hit that repeats the goal's own verification wording (`echo`), a hit in
a dated REOPENED entry that a later-dated CLOSED entry answers (`answered`), a `reopened` that is
about another goal or an artifact (`other-object`), and a sentence-initial "To reopen:" that
tells a later reader how to undo the close (`instruction`, g-115-13657). A row they move below
the requested tier is NAMED on a `discriminators:` line (and in `discriminator_reconciled` under
--json) with the rule that did it, never dropped silently. The line names the first
DISCRIMINATOR_NAMES_SHOWN rows and points at --json for the rest, because one rule can move
well over a hundred rows at once (the `instruction` rule moved 152 on 2026-10-30). The demoted
hit stays in the row and `--min-confidence low` lists it. The close-time gate never sees any of
this.
"""
from __future__ import annotations
import argparse, json, os, subprocess, sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from closed_against_own_note import (  # noqa: E402
    DEMOTION_REASONS, FIELD_PRECEDENCE_RULE, TERMINAL_STATUSES, adjudicate, classify_goal,
    dispositions)

DISCRIMINATOR_NAMES_SHOWN = 12


def load_status(status: str, timeout: int) -> List[Dict[str, Any]]:
    """One status via the daemon-routed query. An unreadable half is NOT an empty half."""
    from _paths import CORE_ROOT, PROJECT_ROOT
    from _runtime_bash import bash_cmd  # resolved bash, posix path (guard-581)
    script = os.path.join(str(CORE_ROOT), "scripts", "aspirations-query.sh")
    proc = subprocess.run(
        bash_cmd(script, "--goal-status", status, "--full"),
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=timeout,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise SystemExit(
            f"REFUSING: aspirations-query.sh --goal-status {status} --full failed "
            f"(rc={proc.returncode}, bytes={len(proc.stdout)}). An unreadable store is "
            f"NOT an empty one (guard-2298).\nstderr tail: {proc.stderr[-500:]}"
        )
    data = json.loads(proc.stdout)
    if not isinstance(data, list):
        raise SystemExit(f"REFUSING: {status} query returned a non-list; shape changed?")
    return data


def main() -> int:
    ap = argparse.ArgumentParser(description=f"{__doc__}\nFIELD PRECEDENCE: {FIELD_PRECEDENCE_RULE}",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--statuses", default=",".join(TERMINAL_STATUSES),
                    help="comma-separated terminal statuses to scan")
    ap.add_argument("--min-confidence", default="medium",
                    choices=["low", "medium", "high"],
                    help="report rows at or above this confidence (default medium)")
    ap.add_argument("--limit", type=int, default=25, help="max rows to print")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of text")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--known", default="",
                    help=("comma-separated goal ids whose flags are already adjudicated. A "
                          "listed goal is still REPORTED but does not count as novel (the "
                          "durable form is the goal's own closure_stands field)"))
    args = ap.parse_args()
    known = frozenset(k.strip().lower() for k in args.known.split(",") if k.strip())

    order = ["low", "medium", "high"]
    floor = order.index(args.min_confidence)
    per_status: Dict[str, Dict[str, int]] = {}
    flagged: List[Dict[str, Any]] = []
    reconciled: List[Dict[str, Any]] = []   # rows field precedence moved below the floor
    discriminated: List[Dict[str, Any]] = []  # rows the discriminators moved below the floor

    for status in [s.strip() for s in args.statuses.split(",") if s.strip()]:
        rows = load_status(status, args.timeout)
        noted = sum(1 for g in rows if g.get("outcome_note") or g.get("progress_note"))
        hits = []
        for g in rows:
            c = classify_goal(g)
            if not c:
                continue
            d = dispositions(g)
            for why in d["ignored"]:
                print(f"[closed-against-own-note] WARN {c['goal_id']}: {why}", file=sys.stderr)
            verdict = adjudicate(c, d["stands"])
            novel_conf = verdict["novel_confidence"]
            c["adjudicated"] = verdict["adjudicated"]
            c["known"] = (c["goal_id"] or "").lower() in known
            c["novel"] = (not c["known"]) and novel_conf in order \
                and order.index(novel_conf) >= floor
            hits.append(c)
        kept = [c for c in hits if order.index(c["confidence"]) >= floor]
        for c in hits:
            prec = c.get("precedence") or {}
            was = prec.get("confidence_without_precedence")
            if was in order and order.index(was) >= floor > order.index(c["confidence"]):
                reconciled.append({"goal_id": c["goal_id"], "status": c["status"],
                                   "was": was, "now": c["confidence"], "why": prec["why"]})
            disc = c.get("discriminators") or {}
            was = disc.get("confidence_without_discriminators")
            if was in order and order.index(was) >= floor > order.index(c["confidence"]):
                discriminated.append({
                    "goal_id": c["goal_id"], "status": c["status"], "was": was,
                    "now": c["confidence"], "reasons": disc["reasons"],
                    "why": "; ".join(f"{r}: {DEMOTION_REASONS[r]}" for r in disc["reasons"])})
        per_status[status] = {"scanned": len(rows), "with_note": noted,
                              "any_marker": len(hits), "flagged": len(kept)}
        flagged.extend(kept)

    flagged.sort(key=lambda c: (not c["novel"], -order.index(c["confidence"]),
                                c["goal_id"] or ""))
    novel = sum(1 for c in flagged if c["novel"])
    result = {"population": per_status, "min_confidence": args.min_confidence,
              "flagged_total": len(flagged), "novel": novel,
              "adjudicated": len(flagged) - novel, "known_goals": sorted(known),
              "field_precedence_rule": FIELD_PRECEDENCE_RULE,
              "precedence_reconciled": reconciled,
              "discriminator_reconciled": discriminated,
              "flagged": flagged[: args.limit],
              "truncated": max(0, len(flagged) - args.limit), "apply_path": None}

    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    for st, p in per_status.items():
        print(f"[closed-against-own-note] {st}: scanned={p['scanned']} "
              f"with_note={p['with_note']} any_marker={p['any_marker']} "
              f"flagged(>={args.min_confidence})={p['flagged']}")
    print(f"[closed-against-own-note] TOTAL flagged={len(flagged)} "
          f"(report-only — no apply path by design)")
    if result["adjudicated"] or known:
        print(f"[closed-against-own-note] novel={novel} adjudicated={result['adjudicated']} "
              f"(adjudicated rows stay listed and counted in flagged; they leave only novel)")
    if reconciled:
        named = ", ".join(f"{r['goal_id']} ({r['was']} -> {r['now']})" for r in reconciled)
        print(f"[closed-against-own-note] precedence: {len(reconciled)} row(s) fell below "
              f">={args.min_confidence} because their only qualifying hit is in a progress_note "
              f"older than the close ({named}); --min-confidence low lists them. "
              f"{FIELD_PRECEDENCE_RULE}")
    if discriminated:
        named = ", ".join(f"{r['goal_id']} ({r['was']} -> {r['now']}: {', '.join(r['reasons'])})"
                          for r in discriminated[:DISCRIMINATOR_NAMES_SHOWN])
        if len(discriminated) > DISCRIMINATOR_NAMES_SHOWN:
            named += (f", … {len(discriminated) - DISCRIMINATOR_NAMES_SHOWN} more "
                      f"(all in --json discriminator_reconciled)")
        print(f"[closed-against-own-note] discriminators: {len(discriminated)} row(s) fell below "
              f">={args.min_confidence} because every qualifying hit is explained by a rule that "
              f"reads the note ({named}); --min-confidence low lists them. The rules: "
              + "; ".join(f"{code} = {why}" for code, why in DEMOTION_REASONS.items()) + ".")
    for c in flagged[: args.limit]:
        top = max(sum(c["fields"].values(), []),
                  key=lambda h: (not (h.get("superseded") or h.get("demoted")),
                                 h["strength"] == "strong", h["position"] == "head",
                                 not h["in_quotes"]))
        tags = []
        prec = c.get("precedence") or {}
        if prec.get("confidence_without_precedence", c["confidence"]) != c["confidence"]:
            tags.append(f"progress_note older than the close: "
                        f"{prec['confidence_without_precedence']} -> {c['confidence']}")
        disc = c.get("discriminators") or {}
        if disc.get("confidence_without_discriminators", c["confidence"]) != c["confidence"]:
            tags.append(f"demoted ({', '.join(disc['reasons'])}): "
                        f"{disc['confidence_without_discriminators']} -> {c['confidence']}")
        if c["adjudicated"]:
            tags.append(f"{'partly adjudicated' if c['novel'] else 'adjudicated'}: "
                        f"{' '.join(c['adjudicated'])}")
        if c["known"]:
            tags.append("known")
        tag = "".join(f" [{t}]" for t in tags)
        print(f"  [{c['confidence']:>6}] {c['goal_id']:<14} {c['status']:<10} {c['title']}{tag}")
        print(f"           {top['label']} @{top['position']}"
              f"{' (QUOTED)' if top['in_quotes'] else ''}: …{top['context']}…")
        for label, why in c["adjudicated"].items():
            print(f"           closure stands ({label}): {why[:150]}")
    if result["truncated"]:
        print(f"  … {result['truncated']} more not shown (--limit)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
