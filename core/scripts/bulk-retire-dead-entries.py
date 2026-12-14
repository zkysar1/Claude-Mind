#!/usr/bin/env python3
"""bulk-retire-dead-entries.py — one-shot curation tool for the
reasoning-bank and guardrail stores.

Identifies and (with --apply) retires entries that have accumulated
significant retrieval volume but produced zero helpful signal:

    status == "active"
    AND retrieval_count >= --min-retrievals (default 100)
    AND times_helpful + times_cited + times_inferred_helpful == 0
    AND age >= --min-age-days (default 30)
    AND retirement is not already pending (no retirement_date set)

Default mode is DRY-RUN — prints candidate counts, samples, and what would
change. Pass --apply to actually flip status to "retired" with a recorded
`retirement_date` and `retirement_reason`. Retirement is reversible: a
follow-up `update-field <id> status active` revives the entry.

Two bars, on purpose (g-115-8553):
  NOMINATION (the defaults above: 100 retrievals, 30 days) is a census. These
  are the shared predicate's own numbers, the ones memevo_bench.py is held to,
  and they answer "which entries are heavily retrieved and have never helped?".
  They do not show that an entry is safe to retire: utilization zeros are not
  grounds to retire on their own (guard-707).
  RETIREMENT (--apply) is held to guard-707's bar: retrieval_count >= 200 AND
  age >= 60 days AND zero helpful/cited/inferred-helpful, and then to two hard
  keeps that no counter can override:
    * doc-referenced: a live file cites the id. The files are guard-707's four
      paths (CLAUDE.md, .claude/skills, .claude/rules, core/config) plus the
      surfaces guard-7787 adds (world/conventions, world/knowledge, meta:
      hand-written documents only, never a .jsonl ledger; .history excluded).
    * review window open: next_review_eligible_at is after today, i.e. a
      curator KEPT the entry (utilization-stats.py honors the same field).
  --apply below the bar exits 2 and writes nothing. A dry-run at the defaults
  says, for the nominated slate, how many entries pass the bar and each hard
  keep, so the census is never read as a retirement list. The citation scan
  proves itself first (an id the corpus cites must be found, an id no store
  issues must not); when it cannot, --apply exits 2 and writes nothing.

To retire a NAMED entry on evidence (a superseding entry, a landed fix, a
falsified premise: the grounds guard-707 requires, which no counter can show),
use the per-id lane, not this tool: the RETIRE step of aspirations-curate-memory
(reasoning-bank-update-field.sh or guardrails-update-field.sh: status, then
retirement_date, then retirement_reason) or, for a guardrail,
guardrail-retire.sh apply <id> retire (its own gates apply). This tool selects
by utilization alone, so it has no --id.

Background:
  Knowledge-system audit (2026-05-09) found ~75% of RB and ~69% of
  guardrails had utilization_score=0 — never produced a helpful event after
  retrieval. P0 #1 (retrieve.py result-filter, commit 81eb405) stops new
  retrievals from inflating retrieval_count on category-mismatched entries.
  P0 #3 (this script) retires the historical pile-up.

  Criteria intentionally avoid `utilization_score` and `times_skipped`
  because they are inflated by pre-2026-04-23 bulk-load behavior
  (skipped > retrieved by 2-3x is documented in the audit). `times_helpful`,
  `times_cited`, and `times_inferred_helpful` only increment on genuine use
  (explicit feedback, citation, or --infer retrieval-application
  respectively); they cannot be inflated the same way. times_inferred_helpful
  was added to the zero-check (g-115-1605) so heavily-retrieved entries
  attested only by the automatic --infer backstop are not mass-retired as
  false-positive dead -- the rest of the system already counts it in
  utility_ratio = (th + 0.5*tih)/rc, so the retire bar must stay consistent.

Usage:
  py -3 core/scripts/bulk-retire-dead-entries.py                    # dry-run census
  py -3 core/scripts/bulk-retire-dead-entries.py --store rb         # only RB
  py -3 core/scripts/bulk-retire-dead-entries.py --min-retrievals 200 \
      --min-age-days 60 --apply --reason "<why this pass>"          # mutate
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _paths import META_DIR, WORLD_DIR  # noqa: E402

RB_PATH = WORLD_DIR / "reasoning-bank.jsonl"
GUARD_PATH = WORLD_DIR / "guardrails.jsonl"


# The retirement predicate is the active-forgetting SEAM, extracted to a pure,
# side-effect-free module (core/scripts/_curation_predicate.py) so this production
# retirement tool AND the MemEvoBench governance-eval (core/scripts/memevo_bench.py)
# share ONE source of truth and can never drift (). Aliased to the historical
# private name so the call sites below and test_bulk_retire_inferred_helpful.py are
# unchanged. The behavior — including the times_inferred_helpful zero-check
# () and the created-date parsing — is identical; the parser now lives in
# the pure module, called internally by is_dead_entry.
from _curation_predicate import is_dead_entry as _is_candidate  # noqa: E402
#  reader seam. Reader-only; with no sidecar every join below falls
# through to the embedded field, so behaviour is unchanged until the writer lands.
from _utilization_store import (  # noqa: E402
    load_counters as _load_counters,
    utilization_of as _utilization_of,
)

# guard-707's retirement bar (). --min-retrievals and --min-age-days keep
# the shared predicate's nomination numbers as their defaults; --apply is held here.
GUARD_707_MIN_RETRIEVALS = 200
GUARD_707_MIN_AGE_DAYS = 60

# Live surfaces OUTSIDE guard-707's four paths that cite ids by hand (guard-7787).
# Hand-written documents only: a .jsonl ledger records use and does not rely on an
# entry (meta/ alone holds several hundred MB of them). .history is skipped as in
# guard-707: copy-on-write snapshots inflate the match count.
_EXTERNAL_DOC_SUFFIXES = frozenset({".md", ".yaml", ".yml", ".json", ".txt"})
_EXTERNAL_SKIP_DIRS = frozenset({".history"})
_FILES_SHOWN = 3  # citing files a KEEP line names; the rest are counted
# An id no store ever issues: the citation scan's negative control.
_NEVER_ISSUED_ID = "rb-987654321012"
_CITATION_SHAPE = re.compile(r"(?<![A-Za-z0-9])(?:rb|guard)-[0-9]+(?![0-9])")


def _read_jsonl(path):
    if not Path(path).exists():
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _summarize(records, candidates, store_label, out=sys.stdout, counters=None):
    """Print counts + a sample of candidates so a human can sanity-check.

    ``counters`` is the g-358-05 sidecar map. It is passed in rather than
    derived from ``store_label`` because that label is a DISPLAY string
    ("Reasoning Bank"), not a KIND ("reasoning-bank") — mapping one to the other
    here would be a second, silently-drifting name table.
    """
    total_active = sum(1 for r in records if r.get("status") == "active")
    print(f"\n=== {store_label} ===", file=out)
    print(f"  Total records:         {len(records)}", file=out)
    print(f"  Active:                {total_active}", file=out)
    print(f"  Retirement candidates: {len(candidates)} "
          f"({len(candidates) / max(total_active, 1) * 100:.1f}% of active)",
          file=out)
    if not candidates:
        return
    # Show top 5 by retrieval_count
    samples = sorted(
        candidates,
        key=lambda r: _utilization_of(r, counters).get("retrieval_count", 0),
        reverse=True,
    )[:5]
    print(f"  Top 5 candidates by retrieval_count:", file=out)
    for r in samples:
        util = _utilization_of(r, counters)
        title_or_rule = r.get("title") or r.get("rule", "")
        title_or_rule = (title_or_rule or "")[:60]
        print(f"    {r.get('id', '?'):10s}  "
              f"rc={util.get('retrieval_count', 0):4d}  "
              f"helpful={util.get('times_helpful', 0)}  "
              f"cited={util.get('times_cited', 0)}  "
              f"created={r.get('created', '?')}  "
              f"cat={r.get('category', '?')[:25]:25s}  "
              f"{title_or_rule}", file=out)


def _parse_review_window(value):
    """next_review_eligible_at as a date, or None when absent or unparseable.

    The reading utilization-stats.py gives the field (its _parse_date; that
    module's hyphenated name cannot be imported): an entry is exempt while the
    date is STRICTLY after today (g-115-8350)."""
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except (ValueError, TypeError):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None


def _external_corpus(world_dir, meta_dir):
    """[(label, text)] of the hand-written documents under world/conventions,
    world/knowledge and meta (guard-7787), labelled by root so a keep that rests
    on one reads as such. An unreadable file is skipped, as the guard-707 reader
    skips it; _citation_controls catches a corpus that came back empty."""
    corpus = []
    for label, root in (("world/conventions", Path(world_dir) / "conventions"),
                        ("world/knowledge", Path(world_dir) / "knowledge"),
                        ("meta", Path(meta_dir))):
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _EXTERNAL_SKIP_DIRS]
            for name in filenames:
                if os.path.splitext(name)[1].lower() not in _EXTERNAL_DOC_SUFFIXES:
                    continue
                path = os.path.join(dirpath, name)
                try:
                    with open(path, "r", encoding="utf-8", errors="ignore") as f:
                        text = f.read()
                except OSError:
                    continue
                rel = os.path.relpath(path, root).replace("\\", "/")
                corpus.append((f"{label}/{rel}", text))
    return corpus


def _build_citation_corpus():
    """(corpus, summary): every file an id may be cited from. guard-707's four
    paths come from guardrail_retire, so this lane and the per-guardrail lane
    cannot disagree about them; the guard-7787 surfaces are added on top."""
    from guardrail_retire import _corpus_summary, _doc_corpus
    framework, scope = _doc_corpus()
    external = _external_corpus(WORLD_DIR, META_DIR)
    summary = {"framework_files": len(framework),
               "framework_scope": _corpus_summary(framework, scope)["scope"],
               "external_files": len(external)}
    return framework + external, summary


def _citation_controls(corpus, doc_referenced):
    """(ok, why). A scan that read nothing, or that matches everything, reports
    'nothing cited' or 'all cited' with the same straight face (verify-before-
    assuming rule 4). So, through the SAME call the candidates go through, an id
    the corpus itself cites must be found and an id no store issues must not."""
    seen = None
    for _label, text in corpus:
        m = _CITATION_SHAPE.search(text)
        if m:
            seen = m.group(0)
            break
    if seen is None:
        return False, "no rb-/guard- citation anywhere in the corpus (it read nothing real)"
    cited, _files = doc_referenced(seen, corpus=corpus)
    if not cited:
        return False, f"positive control failed: {seen} is in the corpus and was not found"
    cited, _files = doc_referenced(_NEVER_ISSUED_ID, corpus=corpus)
    if cited:
        return False, "negative control failed: an id no store issues was reported cited"
    return True, f"positive control {seen} found, negative control not found"


def _load_gate():
    """Read the citation corpus once and prove it before anything leans on it.

    -> {"ok", "why", "corpus", "summary", "doc_referenced"}. ok False means the
    scan cannot be trusted and nothing may be retired on its say-so. That is a
    fail-CLOSED gate: the guardrail engine treats an empty corpus as 'nothing
    cited', which is right for a lane that retires one entry a pass and wrong
    for a bulk rewrite."""
    gate = {"ok": False, "why": "", "corpus": [], "summary": {},
            "doc_referenced": None}
    try:
        from guardrail_retire import doc_referenced
        gate["doc_referenced"] = doc_referenced
        gate["corpus"], gate["summary"] = _build_citation_corpus()
    except Exception as e:  # a scan that failed is a refusal, never a pass
        gate["why"] = f"corpus read failed ({type(e).__name__})"
        return gate
    gate["ok"], gate["why"] = _citation_controls(gate["corpus"],
                                                 gate["doc_referenced"])
    return gate


def _keep_reasons(rec, today, corpus, doc_referenced):
    """Why an at-the-bar entry must NOT be retired whatever its counters say.
    Empty = nothing stands in the way. Each reason names its evidence so a reader
    can judge it: a keep that rests on an archive citation is over-keep, the safe
    side."""
    reasons = []
    cited, files = doc_referenced(rec.get("id", ""), corpus=corpus)
    if cited:
        more = len(files) - _FILES_SHOWN
        reasons.append(f"doc-referenced in {len(files)} live file(s): "
                       f"{', '.join(files[:_FILES_SHOWN])}"
                       + (f" (+{more} more)" if more > 0 else ""))
    window = _parse_review_window(rec.get("next_review_eligible_at"))
    if window is not None and window > today:
        reasons.append(f"review window open until {window.isoformat()}")
    return reasons


def _guard_707_gate(nominated, store_label, today, counters, get_gate,
                    out=None):
    """Hold a nominated slate to guard-707; return the records --apply may retire.

    Retirable = at the guard-707 bar AND no hard keep (a live citation, an open
    review window). Prints how the slate split and why each kept entry was kept.
    Fails closed: when the citation scan cannot be trusted nothing is retirable."""
    out = sys.stdout if out is None else out
    at_bar = [r for r in nominated
              if _is_candidate(r, GUARD_707_MIN_RETRIEVALS,
                               GUARD_707_MIN_AGE_DAYS, today, counters)]
    print(f"  guard-707 gate ({store_label}): {len(nominated)} nominated, "
          f"{len(nominated) - len(at_bar)} below the bar "
          f"(retrieval_count >= {GUARD_707_MIN_RETRIEVALS} AND age >= "
          f"{GUARD_707_MIN_AGE_DAYS} days), {len(at_bar)} at it", file=out)
    if not at_bar:
        return []
    gate = get_gate()
    s = gate["summary"]
    print(f"  citation scan: {s.get('framework_files', 0)} framework file(s) + "
          f"{s.get('external_files', 0)} external doc(s); controls: {gate['why']}",
          file=out)
    if not gate["ok"]:
        print("  CITATION SCAN NOT TRUSTED: nothing is retirable.", file=out)
        return []
    retirable, kept = [], []
    for r in at_bar:
        reasons = _keep_reasons(r, today, gate["corpus"], gate["doc_referenced"])
        (kept if reasons else retirable).append((r, reasons))
    for r, reasons in kept:
        rc = _utilization_of(r, counters).get("retrieval_count", 0)
        print(f"    KEEP    {r.get('id', '?'):10s} rc={rc:4d}  "
              f"{'; '.join(reasons)}", file=out)
    for r, _reasons in retirable:
        rc = _utilization_of(r, counters).get("retrieval_count", 0)
        title = ((r.get("title") or r.get("rule") or "")[:60])
        print(f"    RETIRE  {r.get('id', '?'):10s} rc={rc:4d}  {title}", file=out)
    print(f"  at the bar {len(at_bar)}: kept {len(kept)}, "
          f"retirable {len(retirable)}", file=out)
    if retirable:
        print("  retirable means nothing blocks it, not that it is verified dead: "
              "read each entry first (guard-707).", file=out)
    return [r for r, _reasons in retirable]


def _apply_retirement(path, candidate_ids, reason, today_iso, store_label):
    """Flip status to retired for matching IDs. Uses locked_modify_jsonl so
    concurrent writers cannot clobber the change."""
    if not candidate_ids:
        print(f"  {store_label}: no candidates, skipping write.", file=sys.stderr)
        return 0

    from _fileops import locked_modify_jsonl
    candidate_set = set(candidate_ids)
    counter = {"changed": 0}

    def _modifier(records):
        for rec in records:
            if rec.get("id") in candidate_set and rec.get("status") == "active":
                rec["status"] = "retired"
                rec["retirement_date"] = today_iso
                rec["retirement_reason"] = reason
                counter["changed"] += 1
        return records

    locked_modify_jsonl(path, _modifier)
    print(f"  {store_label}: retired {counter['changed']} entries.",
          file=sys.stderr)
    return counter["changed"]


def main():
    p = argparse.ArgumentParser(
        description="Bulk-retire dead reasoning-bank / guardrail entries.",
        epilog="Default is DRY-RUN (a census). --apply retires only at guard-707's "
               "bar (--min-retrievals >= 200, --min-age-days >= 60) and only "
               "entries no live file cites and no review window covers. A NAMED "
               "entry with evidence goes through the per-id lane (see the module "
               "docstring).",
    )
    p.add_argument("--store", choices=["rb", "guard", "both"], default="both",
                   help="Which store(s) to process (default: both)")
    p.add_argument("--min-retrievals", type=int, default=100,
                   help="Nominate entries with retrieval_count >= this (default "
                        "100, the census). --apply needs >= 200 (guard-707). "
                        "Higher values are more conservative.")
    p.add_argument("--min-age-days", type=int, default=30,
                   help="Nominate entries created at least this many days ago "
                        "(default 30). --apply needs >= 60 (guard-707). "
                        "Protects new entries from premature retirement "
                        "before they accumulate signal.")
    p.add_argument("--reason", type=str,
                   default="audit-2026-05-09-bulk-retire-dead-entries",
                   help="String written to retirement_reason field.")
    p.add_argument("--apply", action="store_true",
                   help="Actually mutate the JSONL files. Without --apply "
                        "this is a dry-run.")
    args = p.parse_args()

    today = date.today()
    today_iso = today.isoformat()

    if args.apply and (args.min_retrievals < GUARD_707_MIN_RETRIEVALS
                       or args.min_age_days < GUARD_707_MIN_AGE_DAYS):
        print(f"REFUSED: --apply retires only at guard-707's bar "
              f"(retrieval_count >= {GUARD_707_MIN_RETRIEVALS} AND age >= "
              f"{GUARD_707_MIN_AGE_DAYS} days); got --min-retrievals "
              f"{args.min_retrievals} --min-age-days {args.min_age_days}. "
              f"Nothing was written.\n"
              f"  Re-run with: --min-retrievals {GUARD_707_MIN_RETRIEVALS} "
              f"--min-age-days {GUARD_707_MIN_AGE_DAYS} --apply\n"
              f"  A named entry with evidence (superseded, landed fix, falsified "
              f"premise) goes through the per-id lane instead; see the module "
              f"docstring.", file=sys.stderr)
        return 2

    print(f"Bulk retire criteria:", file=sys.stderr)
    print(f"  status == active", file=sys.stderr)
    print(f"  AND retirement_date is unset", file=sys.stderr)
    print(f"  AND retrieval_count >= {args.min_retrievals}", file=sys.stderr)
    print(f"  AND times_helpful + times_cited + times_inferred_helpful == 0",
          file=sys.stderr)
    print(f"  AND age >= {args.min_age_days} days "
          f"(created on or before {today - timedelta(days=args.min_age_days)})",
          file=sys.stderr)

    rb_changed = 0
    guard_changed = 0
    gate_box = []

    def _gate():
        # The corpus read is the expensive step; only an at-the-bar entry needs it.
        if not gate_box:
            gate_box.append(_load_gate())
        return gate_box[0]

    if args.store in ("rb", "both"):
        rb = _read_jsonl(RB_PATH)
        # : one sidecar read per store, threaded into BOTH the predicate
        # and the summary so the slate and the numbers printed beside it can
        # never disagree about which counters they judged.
        rb_counters = _load_counters("reasoning-bank")
        rb_candidates = [r for r in rb
                         if _is_candidate(r, args.min_retrievals,
                                          args.min_age_days, today,
                                          rb_counters)]
        _summarize(rb, rb_candidates, "Reasoning Bank", counters=rb_counters)
        rb_retirable = _guard_707_gate(rb_candidates, "Reasoning Bank", today,
                                       rb_counters, _gate)
        if args.apply and rb_retirable:
            rb_changed = _apply_retirement(
                RB_PATH, [r["id"] for r in rb_retirable],
                args.reason, today_iso, "rb",
            )

    if args.store in ("guard", "both"):
        guard = _read_jsonl(GUARD_PATH)
        guard_counters = _load_counters("guardrails")
        guard_candidates = [r for r in guard
                            if _is_candidate(r, args.min_retrievals,
                                             args.min_age_days, today,
                                             guard_counters)]
        _summarize(guard, guard_candidates, "Guardrails",
                   counters=guard_counters)
        guard_retirable = _guard_707_gate(guard_candidates, "Guardrails", today,
                                          guard_counters, _gate)
        if args.apply and guard_retirable:
            guard_changed = _apply_retirement(
                GUARD_PATH, [r["id"] for r in guard_retirable],
                args.reason, today_iso, "guard",
            )

    if args.apply and gate_box and not gate_box[0]["ok"]:
        print(f"REFUSED: the citation scan could not be trusted "
              f"({gate_box[0]['why']}); nothing was written.", file=sys.stderr)
        return 2

    print(file=sys.stderr)
    if args.apply:
        print(f"Applied: rb={rb_changed} guard={guard_changed}",
              file=sys.stderr)
    else:
        print("DRY-RUN — no files modified. Pass --apply to retire "
              "(--min-retrievals 200 --min-age-days 60 or higher).",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
