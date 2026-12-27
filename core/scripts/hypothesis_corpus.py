#!/usr/bin/env python3
"""Deduped hypothesis-corpus union: census and arm-aware grep (gap-144, gap-208).

THE QUESTION. "What is in the hypothesis pipeline, counted once?" Every corpus-wide
measurement starts by rebuilding the same union by hand: the live store plus its
archive, deduped by id. Done as two `pipeline-read.sh --stage` calls it is wrong in a
way that does not look wrong: the archive holds an older copy of every record that was
archived and later written again, so a line-union double counts and scores stale
outcomes (guard-3523: 1,835 lines over 1,536 ids, 299 of them twins). A stage-filtered
read cannot repair it, because `--stage resolved` omits the live stage=archived
tombstones where post-archival writes land (guard-6560, rb-7099).

WHAT THIS ADDS, AND WHAT IT DOES NOT RE-DERIVE. The union, its LIVE-WINS precedence and
the two health axes belong to `hypothesis-capitalization.py` and are imported from it
(`load_corpus`, `compute`): one precedence rule, one accuracy denominator, no second
loader to drift. This module adds only what that report cannot show:

  * rows -> ids with the dropped rows accounted for, and how many dropped archive twins
    differed from the live copy that won (the at-risk set of any stage-filtered read);
  * the stage x outcome cross-tab, every bucket n-stated, `(none)` kept as a bucket;
  * positive controls, so a number is believable before it is quoted (below);
  * `--out FILE`: the selected records as a JSON array (the archived arm alone is ~12 MB,
    so the corpus belongs in a file, not a terminal);
  * `--grep LITERAL`: an entity-literal match over the WHOLE text of every selected
    record, printing per hit its stage, outcome, confidence, resolves_by and the sentences
    where the record declares an UNRESOLVABLE or confound arm. A candidate that negates an
    existing claim is often already that claim's pre-registered UNRESOLVABLE branch, which
    a match on the claim field cannot see (rb-10572).
  * `--reflection`: the reflection census /reflect --full-cycle Phase A step 2 reads. Per
    selected stage: records, `reflected` present n/N (the rb-245 schema probe), scoreable
    (CONFIRMED + CORRECTED) and reflectable-unreflected, the daemon's `--unreflected`
    predicate (stage resolved or archived, not `reflected`) narrowed by
    `_reflectable.is_reflectable`; then the total and the first ids. With `--out FILE` the
    reflectable-unreflected records are written as the JSON array
    `reflection-ownership-split.py --stdin` reads. The stores are read in-process, so the
    multi-megabyte `--stage archived` stdout that once truncated a hand pipe never exists
    (core/config/rationale/full-cycle-reflection-census.md).
  * `--brief`: one compact row per selected record (id, stage, category, title, claim cut
    to CLAIM_CHARS with its full length, confidence, resolves_by), sorted by stage then
    category, then `by_category`. The sq-009 handler's and respond 7.5b's duplicate check
    reads these rows instead of two whole `pipeline-read.sh --stage` dumps (LLM-reduction
    item 520). A truncated view of a large stage looked complete; these rows are the whole
    selection, and a cut claim says so.

CONTROLS. Any FAIL exits 4 with `INVALID RUN` on stderr and NOTHING on stdout; an
inventory printed past a failed control reads exactly like a valid one.
  stores_present     both store files were read (a lost archive drops the denominator).
  corpus_nonempty    a zero-record corpus is a failed read, never "0%"; (--reflection, --brief)
                     it is an answer where `--counts` holds nothing at any stage either.
  dedup_accounting   rows keyed - ids == overlap + within-file duplicates.
  conservation       sum(by_stage) == sum(by_outcome) == ids.
  accuracy_reconcile union verdicted/confirmed/corrected == `pipeline-read.sh --accuracy`
                     (the daemon's own meta, a separate code path).
  stage_reconcile    union by_stage == `pipeline-read.sh --counts`.
  unreflected_reconcile (--reflection) union reflectable-unreflected ==
                     `_reflectable.count_reflectable(pipeline-read.sh --unreflected)`.
  selection_nonempty the stage filter matched something, or (--reflection, --brief) `--counts`
                     holds nothing at those stages either: nothing resolved, or nothing in flight.
  expect_id          every `--expect-id` is in the selection (a known id found, so an
                     empty grep is believable).
  matcher_self_test  (grep) the matcher finds a selected record's own id.
The reconcile controls always run on the WHOLE union, whatever `--stage` selects.

EXIT CODES (the decision, so a caller branches in bash; sq013-dedup-probe.py's shape):
  0  census issued; or grep ran, every control passed, zero hits
  2  usage, an unreadable input, or the independent count could not be taken
  3  grep only: at least one hit (stdout names them)
  4  INVALID RUN: a control failed
A traceback exits 1. argparse also exits 2, which is the same meaning (usage).

WHAT IT DOES NOT DO. It reads; it moves, archives and edits nothing. It does not decide
whether a hit is a duplicate (the arms are printed so the agent reads them). It does not
diff one firing's id set against the previous firing's (a separate gap). It counts the
reflection backlog but does not split it by owner (`reflection-ownership-split.py` does).
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import _reflectable  # noqa: E402  (the one definition of "reflectable", )

EXIT_OK, EXIT_USAGE, EXIT_HITS, EXIT_INVALID = 0, 2, 3, 4

VALID_STAGES = ("discovered", "active", "measurement-pending", "resolved", "archived")
NO_VALUE = "(none)"

# Free-text fields where a record declares how it can end other than CONFIRMED/CORRECTED.
ARM_FIELDS = ("resolution_criteria", "premortem", "amendment", "resolution_method", "rationale")
ARM_TOKENS = ("UNRESOLVABLE", "confound")
ARM_WINDOW = 80
DEFAULT_MAX_HITS = 40
# The stages the daemon's `--unreflected` branch admits (mind_api/src/world/pipeline.py).
REFLECTION_STAGES = ("resolved", "archived")
REFLECTION_IDS_SHOWN = 10
# --brief: enough of a claim to judge overlap; the full record is one `pipeline-read.sh --id` away.
CLAIM_CHARS = 240


class Unavailable(Exception):
    """An input could not be read or written: exit 2, never a silent empty."""


def capitalization():
    """The module that owns the union, its precedence and the two axes."""
    mod = sys.modules.get("hypothesis_capitalization")
    if mod is None:
        spec = importlib.util.spec_from_file_location(
            "hypothesis_capitalization", SCRIPT_DIR / "hypothesis-capitalization.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hypothesis_capitalization"] = mod
        spec.loader.exec_module(mod)
    return mod


def _label(value):
    return value if isinstance(value, str) and value else NO_VALUE


def tally(records):
    """(by_stage, by_outcome, stage x outcome) over an id -> record mapping."""
    by_stage, by_outcome = collections.Counter(), collections.Counter()
    cross = collections.defaultdict(collections.Counter)
    for rec in records.values():
        stage, outcome = _label(rec.get("stage")), _label(rec.get("outcome"))
        by_stage[stage] += 1
        by_outcome[outcome] += 1
        cross[stage][outcome] += 1
    return by_stage, by_outcome, cross


def _stage_order(counter):
    known = [s for s in VALID_STAGES if s in counter]
    return known + sorted(s for s in counter if s not in VALID_STAGES)


def _by_count(counter):
    return sorted(counter, key=lambda k: (-counter[k], k))


def select(records, stages):
    if not stages:
        return dict(records)
    return {rid: rec for rid, rec in records.items() if rec.get("stage") in stages}


# --------------------------------------------------------------------------
# Independent count (the reconcile controls' second source)
# --------------------------------------------------------------------------

def _wrapper_json(flag):
    from _runtime_bash import bash_cmd
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "pipeline-read.sh", flag),
                              capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable(f"pipeline-read.sh {flag} could not run: {exc}")
    if proc.returncode != 0 or not proc.stdout.strip():
        raise Unavailable(f"pipeline-read.sh {flag} failed rc={proc.returncode} "
                          f"bytes={len(proc.stdout)}: {proc.stderr.strip()[:200]}")
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise Unavailable(f"pipeline-read.sh {flag} printed non-JSON "
                          f"({len(proc.stdout)} bytes): {exc}")


def independent_counts(reconcile_json, reflection=False):
    """{"accuracy": {...}, "counts": {...}} from the daemon's own meta, or a test seam.

    With `reflection`, also "unreflected": the `pipeline-read.sh --unreflected` array."""
    if reconcile_json:
        try:
            data = json.loads(Path(reconcile_json).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Unavailable(f"--reconcile-json {reconcile_json} unreadable: {exc}")
    else:
        data = {"accuracy": _wrapper_json("--accuracy"), "counts": _wrapper_json("--counts")}
        if reflection:
            data["unreflected"] = _wrapper_json("--unreflected")
    # A missing key must be an error: an absent total read as 0 would reconcile with an
    # empty union and bless it.
    acc, counts = data.get("accuracy"), data.get("counts")
    if not isinstance(acc, dict) or not all(k in acc for k in ("total_resolved", "confirmed", "corrected")):
        raise Unavailable("independent accuracy block lacks total_resolved/confirmed/corrected")
    if not isinstance(counts, dict) or not all(s in counts for s in VALID_STAGES):
        raise Unavailable("independent stage counts lack one of " + ", ".join(VALID_STAGES))
    if reflection and not isinstance(data.get("unreflected"), list):
        raise Unavailable("independent block lacks the --unreflected array")
    return data


# --------------------------------------------------------------------------
# Controls
# --------------------------------------------------------------------------

def _control(name, ok, detail):
    return {"name": name, "status": "PASS" if ok else "FAIL", "detail": detail}


def unreflected_reflectable(rec):
    """The daemon's `--unreflected` predicate, narrowed to records reflection can learn from."""
    return (rec.get("stage") in REFLECTION_STAGES and not rec.get("reflected")
            and _reflectable.is_reflectable(rec))


def whole_union_controls(hc, records, diag, independent, reflection=False, brief=False):
    """Controls that describe the WHOLE union, whatever the stage selection."""
    out = []
    missing = diag.get("missing") or []
    out.append(_control("stores_present", not missing,
                        "both store files read" if not missing else "missing: " + ", ".join(missing)))
    # No record at all is an answer to "what is left to reflect on" and "what is in flight",
    # never to a rate, and only where the stored counts hold none at any stage either.
    none_formed = (reflection or brief) and independent is not None and not any(independent["counts"].values())
    out.append(_control("corpus_nonempty", bool(records) or none_formed,
                        f"{len(records)} ids" if records else
                        "0 ids, and --counts holds none at any stage" if none_formed else
                        "0 records loaded: a failed read, not a 0% rate"))
    keyed = sum(f["rows"] for f in diag.get("files", []))
    dropped = keyed - len(records)
    accounted = diag.get("overlap_ids", 0) + diag.get("duplicate_rows_within_file", 0)
    out.append(_control("dedup_accounting", dropped == accounted,
                        f"{keyed} keyed rows - {len(records)} ids = {dropped} dropped; "
                        f"overlap {diag.get('overlap_ids', 0)} + within-file "
                        f"{diag.get('duplicate_rows_within_file', 0)} = {accounted}"))
    by_stage, by_outcome, _ = tally(records)
    s_sum, o_sum = sum(by_stage.values()), sum(by_outcome.values())
    out.append(_control("conservation", s_sum == o_sum == len(records),
                        f"by_stage {s_sum} = by_outcome {o_sum} = ids {len(records)}"))
    if independent is None:
        out.append({"name": "accuracy_reconcile", "status": "SKIPPED",
                    "detail": "--no-reconcile: the population was not independently counted"})
        out.append({"name": "stage_reconcile", "status": "SKIPPED",
                    "detail": "--no-reconcile: the population was not independently counted"})
        if reflection:
            out.append({"name": "unreflected_reconcile", "status": "SKIPPED",
                        "detail": "--no-reconcile: the backlog was not independently counted"})
        return out
    axes = hc.compute(records)["accuracy"]
    acc = independent["accuracy"]
    pairs = (("total_resolved", axes["verdicted"]), ("confirmed", axes["confirmed"]),
             ("corrected", axes["corrected"]))
    diffs = [f"{k} independent {acc[k]} vs union {v}" for k, v in pairs if acc[k] != v]
    out.append(_control("accuracy_reconcile", not diffs,
                        "pipeline-read.sh --accuracy agrees: total_resolved "
                        f"{acc['total_resolved']}, confirmed {acc['confirmed']}, "
                        f"corrected {acc['corrected']}" if not diffs else "; ".join(diffs)))
    counts = independent["counts"]
    sdiffs = [f"{s} independent {counts[s]} vs union {by_stage.get(s, 0)}"
              for s in VALID_STAGES if counts[s] != by_stage.get(s, 0)]
    out.append(_control("stage_reconcile", not sdiffs,
                        "pipeline-read.sh --counts agrees on all five stages"
                        if not sdiffs else "; ".join(sdiffs)))
    if reflection:
        queue = independent["unreflected"]
        theirs = _reflectable.count_reflectable(queue)
        ours = sum(1 for rec in records.values() if unreflected_reflectable(rec))
        out.append(_control("unreflected_reconcile", theirs == ours,
                            f"pipeline-read.sh --unreflected agrees: {ours} reflectable of "
                            f"{len(queue)} rows" if theirs == ours else
                            f"reflectable-unreflected independent {theirs} (of {len(queue)} "
                            f"--unreflected rows) vs union {ours}"))
    return out


def reflection_census(chosen):
    """Per selected stage: records, `reflected` present, scoreable, reflectable-unreflected."""
    by_stage = {}
    for stage in _stage_order(collections.Counter(_label(r.get("stage")) for r in chosen.values())):
        rows = [r for r in chosen.values() if _label(r.get("stage")) == stage]
        by_stage[stage] = {
            "records": len(rows),
            "reflected_present": sum(1 for r in rows if "reflected" in r),
            "scoreable": sum(1 for r in rows if _reflectable.is_reflectable(r)),
            "reflectable_unreflected": sum(1 for r in rows if unreflected_reflectable(r)),
        }
    ids = sorted(rid for rid, rec in chosen.items() if unreflected_reflectable(rec))
    return {"by_stage": by_stage, "total": len(ids), "ids": ids}


def _one_line(value):
    return " ".join(value.split()) if isinstance(value, str) else value


def brief_rows(chosen):
    """One compact row per selected record, sorted by stage, then category, then id."""
    rows = []
    for rec in chosen.values():
        claim = _one_line(rec.get("claim"))
        row = {"id": rec.get("id"), "stage": _label(rec.get("stage")),
               "category": _label(rec.get("category")), "title": _one_line(rec.get("title")),
               "claim": claim}
        if isinstance(claim, str):
            row["claim_chars"] = len(claim)
            if len(claim) > CLAIM_CHARS:
                row["claim"] = claim[:CLAIM_CHARS] + "..."
        row["confidence"] = rec.get("confidence")
        row["resolves_by"] = rec.get("resolves_by")
        rows.append(row)
    order = {s: i for i, s in enumerate(VALID_STAGES)}
    rows.sort(key=lambda r: (order.get(r["stage"], len(order)), r["stage"], r["category"], str(r["id"])))
    return rows


# --------------------------------------------------------------------------
# Grep
# --------------------------------------------------------------------------

def record_text(rec):
    """Every string/number VALUE in the record, keys excluded (a literal such as a field
    name would otherwise hit every record that carries the key)."""
    parts = []

    def walk(node):
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)
        elif node is not None and not isinstance(node, bool):
            parts.append(str(node))

    walk(rec)
    return "\n".join(parts)


def matched_literals(rec, literals):
    haystack = record_text(rec).lower()
    return [lit for lit in literals if lit.lower() in haystack]


def arms_of(rec):
    """The windows of text, in the record's declared-arm fields, around each arm token."""
    arms = []
    for field in ARM_FIELDS:
        value = rec.get(field)
        if not isinstance(value, str):
            continue
        text = " ".join(value.split())
        for token in ARM_TOKENS:
            at = text.lower().find(token.lower())
            if at >= 0:
                lo, hi = max(0, at - ARM_WINDOW), at + len(token) + ARM_WINDOW
                arms.append({"field": field, "token": token,
                             "text": ("..." if lo else "") + text[lo:hi] + ("..." if hi < len(text) else "")})
    return arms


def hit_row(rec, literals):
    return {"id": rec.get("id"), "stage": _label(rec.get("stage")),
            "outcome": _label(rec.get("outcome")), "confidence": rec.get("confidence"),
            "resolves_by": rec.get("resolves_by"),
            "matched": matched_literals(rec, literals), "arms": arms_of(rec)}


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def write_out(path, records):
    """Exclusive create: never overwrite (a store file passed by mistake already exists)."""
    target = Path(path)
    if not target.parent.is_dir():
        raise Unavailable(f"--out directory does not exist: {target.parent}")
    try:
        with open(target, "x", encoding="utf-8") as handle:
            json.dump(records, handle, ensure_ascii=False, indent=1)
    except FileExistsError:
        raise Unavailable(f"--out target already exists: {target} (this tool never overwrites; pick a new path)")
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise Unavailable(f"--out write failed: {exc}")
    return target.stat().st_size


def _pct(value):
    return "n/a" if value is None else f"{value}%"


def render(report):
    c, d = report["corpus"], report["diagnostics"]
    lines = [
        f"hypothesis-corpus: scope={c['scope']} | rows keyed {c['rows_keyed']} -> ids {c['distinct_ids']} "
        f"(dropped {c['rows_dropped']}: overlap {d['overlap_ids']}, within-file {d['duplicate_rows_within_file']}; "
        f"no-id rows {d['rows_without_id']}, malformed lines {d['malformed_lines']})",
        f"  overlap ids whose archive twin differs from the live copy that won: "
        f"{d['overlap_content_differs']} of {d['overlap_ids']}",
        f"  selected {c['selected']} of {c['distinct_ids']} ids",
    ]
    for ctl in report["controls"]:
        lines.append(f"  control {ctl['name']}: {ctl['status']} -- {ctl['detail']}")
    if "reflection" in report:
        refl = report["reflection"]
        for stage, row in refl["by_stage"].items():
            lines.append(f"reflection {stage}: records {row['records']} | `reflected` present "
                         f"{row['reflected_present']}/{row['records']} | scoreable {row['scoreable']} | "
                         f"reflectable-unreflected {row['reflectable_unreflected']}")
        shown = ", ".join(str(i) for i in refl["ids"][:REFLECTION_IDS_SHOWN])
        more = len(refl["ids"]) - REFLECTION_IDS_SHOWN
        lines.append(f"reflectable-unreflected total: {refl['total']}" + (f" -- {shown}" if shown else "")
                     + (f", +{more} more" if more > 0 else ""))
    elif "rows" in report:
        lines.extend(json.dumps(row, ensure_ascii=False) for row in report["rows"])
        lines.append("by_category: " + " | ".join(f"{k} {n}" for k, n in report["by_category"].items()))
        cut = sum(1 for row in report["rows"] if (row.get("claim_chars") or 0) > CLAIM_CHARS)
        if cut:
            lines.append(f"{cut} claim(s) cut at {CLAIM_CHARS} characters: read one whole with "
                         "pipeline-read.sh --id <id>")
    elif "hits" not in report:
        by_stage, by_outcome, cross = report["by_stage"], report["by_outcome"], report["stage_x_outcome"]
        lines.append("by_stage: " + " | ".join(f"{s} {by_stage[s]}" for s in by_stage))
        lines.append("by_outcome: " + " | ".join(f"{o} {by_outcome[o]}" for o in by_outcome))
        lines.append("stage x outcome:")
        for stage, row in cross.items():
            lines.append(f"  {stage}: " + " | ".join(f"{o} {n}" for o, n in row.items()))
        acc, comp = report["accuracy_axis"], report["completion_axis"]["capitalization"]
        sub = report["completion_axis"]["subpopulations"]
        lines.append(f"accuracy axis: {_pct(acc['accuracy_pct'])} of {acc['verdicted']} verdicted "
                     f"({acc['confirmed']} confirmed / {acc['corrected']} corrected)")
        lines.append(f"completion axis: {_pct(comp['capitalization_pct'])} of {comp['terminal']} terminal "
                     f"({comp['learned']} learned / {comp['lost']} lost); "
                     f"{sub['undated']['n']} terminal records carry no outcome_date")
    else:
        hits, shown = report["hits"], report["hits_shown"]
        lines.append(f"grep {report['literals']}: {len(hits)} hit(s) in {c['selected']} selected records")
        for hit in hits[:shown]:
            lines.append(f"  {hit['id']} | stage={hit['stage']} | outcome={hit['outcome']} | "
                         f"confidence={hit['confidence']} | resolves_by={hit['resolves_by']} | "
                         f"matched: {', '.join(hit['matched'])}")
            for arm in hit["arms"]:
                lines.append(f"      arm[{arm['field']}/{arm['token']}]: {arm['text']}")
        if len(hits) > shown:
            lines.append(f"  ... {len(hits) - shown} more hit(s) not shown (--max-hits {shown}); "
                         "use --out FILE for all of them")
    if report.get("out"):
        lines.append(f"out: {report['out']['path']} ({report['out']['records']} records, "
                     f"{report['out']['bytes']} bytes)")
    return lines


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(
        prog="hypothesis-corpus.sh",
        description="Deduped hypothesis-corpus union (live store + archive, id-keyed, LIVE wins): "
                    "census with positive controls, or an arm-aware grep. Read-only.")
    ap.add_argument("--stage", action="append", default=[], metavar="STAGE[,STAGE...]",
                    help="select by the winning copy's stage (" + ", ".join(VALID_STAGES) +
                         "); default all. Reconcile controls always run on the whole union")
    ap.add_argument("--grep", action="append", default=[], metavar="LITERAL",
                    help="case-insensitive literal over every value of every selected record; "
                         "repeatable (a record matches if ANY literal does). Exit 3 on a hit")
    ap.add_argument("--expect-id", action="append", default=[], metavar="ID",
                    help="a record that must be in the selection, else INVALID RUN; the positive "
                         "control that makes a zero-hit grep believable")
    ap.add_argument("--reflection", action="store_true",
                    help="reflection census per stage, reconciled against pipeline-read.sh "
                         "--unreflected; with --out, write the reflectable-unreflected records")
    ap.add_argument("--brief", action="store_true",
                    help="one compact row per selected record (id, stage, category, title, claim "
                         f"cut to {CLAIM_CHARS} characters with its length, confidence, resolves_by), "
                         "then by_category; an empty selection only where --counts agrees")
    ap.add_argument("--out", metavar="FILE",
                    help="write the selected records (grep: the hits; --reflection: the "
                         "reflectable-unreflected ones) as a JSON array; refuses to overwrite an existing path")
    ap.add_argument("--max-hits", type=int, default=DEFAULT_MAX_HITS,
                    help=f"grep hits printed (default {DEFAULT_MAX_HITS}); --out holds all")
    ap.add_argument("--json", action="store_true", help="emit the report as JSON")
    ap.add_argument("--no-reconcile", action="store_true",
                    help="skip the reconcile controls; the output says they were skipped")
    ap.add_argument("--world-dir", default=None, help="override WORLD_DIR (tests)")
    ap.add_argument("--reconcile-json", default=None,
                    help='test seam: {"accuracy": {...}, "counts": {...}} (and, for --reflection, '
                         '"unreflected": [...]) instead of the daemon')
    return ap


def _parse_stages(raw):
    stages = [s.strip() for chunk in raw for s in chunk.split(",") if s.strip()]
    bad = [s for s in stages if s not in VALID_STAGES]
    if bad:
        raise Unavailable(f"unknown --stage {', '.join(bad)} (valid: {', '.join(VALID_STAGES)})")
    return stages


def run(args):
    stages = _parse_stages(args.stage)
    literals = [lit for lit in args.grep]
    if any(not lit.strip() for lit in literals):
        raise Unavailable("--grep needs a non-empty literal")
    if args.max_hits < 0:
        raise Unavailable("--max-hits must be >= 0")
    if sum((bool(args.reflection), bool(literals), bool(args.brief))) > 1:
        raise Unavailable("--reflection, --grep and --brief are separate modes; run them as separate calls")

    hc = capitalization()
    records, diag = hc.load_corpus(args.world_dir)
    independent = None if args.no_reconcile else independent_counts(args.reconcile_json, args.reflection)
    controls = whole_union_controls(hc, records, diag, independent, args.reflection, args.brief)

    chosen = select(records, stages)
    # `--reflection` asks what is left to do and `--brief` what is in flight, so "none" is an
    # answer, but only where the daemon's own counts hold nothing at these stages either.
    none_yet = ((args.reflection or args.brief) and independent is not None
                and not any(independent["counts"][s] for s in stages or VALID_STAGES))
    controls.append(_control("selection_nonempty", bool(chosen) or none_yet,
                             f"{len(chosen)} of {len(records)} ids selected"
                             + (", and --counts holds none at these stages" if none_yet else "")))
    for want in args.expect_id:
        controls.append(_control("expect_id", want in chosen,
                                 f"{want} " + ("is in the selection" if want in chosen else
                                               "is NOT in the selection (stage filter, or the corpus is missing it)")))
    if literals and chosen:
        probe = chosen[sorted(chosen)[0]]
        controls.append(_control("matcher_self_test", bool(matched_literals(probe, [str(probe.get("id"))])),
                                 f"matcher finds the selected record {probe.get('id')} by its own id"))

    keyed = sum(f["rows"] for f in diag["files"])
    report = {
        "corpus": {"scope": "all stages" if not stages else "stages: " + ",".join(stages),
                   "rows_keyed": keyed, "distinct_ids": len(records), "rows_dropped": keyed - len(records),
                   "selected": len(chosen)},
        "diagnostics": diag,
        "controls": controls,
    }
    failed = [c for c in controls if c["status"] == "FAIL"]
    if failed:
        return report, failed

    if args.reflection:
        refl = reflection_census(chosen)
        report["reflection"] = refl
        to_write = [chosen[rid] for rid in refl["ids"]]
    elif args.brief:
        rows = brief_rows(chosen)
        by_category = collections.Counter(r["category"] for r in rows)
        report.update({"rows": rows, "by_category": {k: by_category[k] for k in _by_count(by_category)}})
        to_write = [chosen[r["id"]] for r in rows]
    elif literals:
        hits = [hit_row(chosen[rid], literals) for rid in sorted(chosen) if matched_literals(chosen[rid], literals)]
        report.update({"literals": literals, "hits": hits, "hits_shown": min(len(hits), args.max_hits)})
        to_write = [chosen[h["id"]] for h in hits]
    else:
        by_stage, by_outcome, cross = tally(chosen)
        axes = hc.compute(chosen)
        report.update({
            "by_stage": {s: by_stage[s] for s in _stage_order(by_stage)},
            "by_outcome": {o: by_outcome[o] for o in _by_count(by_outcome)},
            "stage_x_outcome": {s: {o: cross[s][o] for o in _by_count(cross[s])} for s in _stage_order(cross)},
            "accuracy_axis": axes["accuracy"],
            "completion_axis": {"capitalization": axes["capitalization"],
                                "subpopulations": axes["subpopulations"]},
        })
        to_write = [chosen[rid] for rid in sorted(chosen)]
    if args.out:
        size = write_out(args.out, to_write)
        report["out"] = {"path": str(args.out), "records": len(to_write), "bytes": size}
    return report, []


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        report, failed = run(args)
    except Unavailable as exc:
        print(f"[hypothesis-corpus] ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if failed:
        print("[hypothesis-corpus] INVALID RUN -- no result issued. Failed control(s):", file=sys.stderr)
        for ctl in failed:
            print(f"  {ctl['name']}: {ctl['detail']}", file=sys.stderr)
        return EXIT_INVALID
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print("\n".join(render(report)))
    return EXIT_HITS if report.get("hits") else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
