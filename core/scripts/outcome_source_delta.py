#!/usr/bin/env python3
"""outcome_source_delta.py -- the per-source delta behind the completion report's Outcome Delta section.

Why this exists (g-115-5531): agent-completion-report Phase 2 step 12 called `compute_source_delta` and nothing
defined it (rb-1976: a helper that is called and never defined is a phantom), so every report run improvised the
comparison. The improvisation read two non-events as outcome movement, and movement silences the process-vs-outcome
divergence warning that section exists to raise:

  1. A box's own path. `sources.git.mind_repo` is the working directory of whichever box wrote the shared
     outcome-metrics.yaml last, so it flipped between two checkouts with nothing in the product changing (recorded
     in rb-6491 and guard-2841; seen again on 2026-08-09, 08-30, 09-02 and 10-21 in this goal's own reports).
  2. A window counter. `sources.ci.runs_total` counts the runs inside the last `window_hours`: a LEVEL that rises and
     falls as runs enter and leave the window (6 -> 2, then 4 -> 6) while `pass_rate`, the field that carries the
     signal, held at 1.0 on both sides.

The producer knows which of its fields are which, so it says so. The live file carries a top-level `field_roles`
mapping, written by the domain's collector beside `window_hours`:

  field_roles:
    <source>:
      identity: [<field>, ...]   # names a box, a repo or a collector run: never movement
      windowed: [<field>, ...]   # an absolute count over window_hours: never movement by itself

A field named in neither list is OBSERVABLE, and a change in it is movement. With no `field_roles` every field is
observable, the behaviour this replaces, and the output says so rather than passing it off as a measurement.

A source may also carry a `coverage` block beside its fields (g-378-18112): the producer's own statement of what its
probes touch and what a FLAT reading is not. It is never a measured field — it is stripped before the walk — and on a
flat summary its clause is appended, so a leg that never observes the event a window holds (a git leg reading repo
presence only, on a window that holds merged PRs) no longer reads as "nothing happened". The clause names no source
and no key beyond `coverage` and its documented keys.

Scope: this decides `moved` and nothing else. `substantive` (is a move a real event or a collection artifact:
guard-2306, guard-3461) stays the report's judgement over the bullets in Phase 2 step 12, and only a source that
`moved` can be substantive. Domain-free: the code consults no field name; the two cases above are the measured ones.

Usage:
  py -3 core/scripts/outcome_source_delta.py --now <outcome-metrics.yaml> [--prior <last-outcome-snapshot.yaml>]
Prints one JSON object and exits 0. A file that cannot be read, a malformed `field_roles`, or a source whose value is
not a mapping of fields exits 2 with the reason on stderr and prints no JSON: an unread file must never look like a flat
delta.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ABSENT = "(absent)"
ROLES = ("identity", "windowed")


def _same(a, b) -> bool:
    """Equal values. A bool never equals a number, which Python's own == would let through (True == 1.0)."""
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _fmt(v) -> str:
    return v if isinstance(v, str) else json.dumps(v, default=str)


def _role_fields(roles: dict, role: str) -> set:
    fields = roles.get(role, [])
    if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
        raise ValueError(f"field_roles: `{role}` must be a list of field names, got {fields!r}")
    return set(fields)


def _coverage_clause(cov) -> str:
    """A source's `coverage` block rendered as one clause that says what a FLAT reading is not ().

    A leg whose fields are all identity-classified (or that simply never observes the event a window holds) reads
    flat on a window that genuinely moved. "flat" then reads as "nothing happened" — the misreading this clause
    exists to prevent. The producer's own statement of what its probes touch is carried in the yaml's `coverage`
    mapping; this function names no source and no key beyond `coverage` and its documented keys, so a leg that
    declares none renders nothing and a leg that declares one cannot drift from the code that wrote it."""
    if not isinstance(cov, dict):
        return ""
    counts = cov.get("counts")
    if not counts:
        return ""
    clause = f"Scope: {counts}"
    excludes = cov.get("excludes")
    if excludes:
        clause += f"; excludes {excludes}"
    flat_not = cov.get("flat_does_not_mean")
    if flat_not:
        flat_means = cov.get("flat_means") or "no observable change"
        clause += f". A flat reading means {flat_means} — NOT '{flat_not}'"
    authority = cov.get("merge_authority")
    if authority:
        clause += f". Merge authority: {authority}"
    return clause


def compute_source_delta(prior: dict, now: dict, roles: dict | None = None) -> dict:
    """One source's delta: available, moved, delta_summary, and `changed` / `ignored` as the evidence behind them.

    `moved` is True when a field outside the source's identity and windowed roles changed value, appeared or
    disappeared. A source with no prior reading is an initial reading and a source missing from `now` was not
    measured: neither moved. Every change the roles leave out is still printed in delta_summary, so a suppressed
    move is never silent (guard-2841)."""
    prior, now, roles = prior or {}, now or {}, roles or {}
    if not isinstance(roles, dict):
        raise ValueError(f"field_roles: a source's roles must be a mapping, got {roles!r}")
    role_of = {f: r for r in ROLES for f in _role_fields(roles, r)}  # a malformed declaration fails on every source
    if not now:
        return {"available": False, "moved": False, "delta_summary": "not measured (absent from the live file)",
                "changed": [], "ignored": []}
    if not prior:
        return {"available": True, "moved": False, "delta_summary": "initial reading (no prior reading of this source)",
                "changed": [], "ignored": []}
    # `coverage` describes what the leg's probes touch, not a measured field: it is stripped from BOTH sides before
    # the walk so its change can never set moved or appear as an ignored row, and rendered on a FLAT summary so the
    # flat reading carries its own caveat (). The clause comes from `now` (the live declaration); if a leg
    # stopped declaring it, that stop is not movement either.
    cov = now.pop("coverage", None)
    prior.pop("coverage", None)
    changed, ignored = [], []
    for field in dict.fromkeys([*now, *prior]):
        before, after = prior.get(field, ABSENT), now.get(field, ABSENT)
        if _same(before, after):
            continue
        row = {"field": field, "prior": before, "now": after}
        if field in role_of:
            ignored.append({**row, "role": role_of[field]})
        else:
            changed.append(row)
    summary = "; ".join(f"{c['field']} {_fmt(c['prior'])} -> {_fmt(c['now'])}" for c in changed) or "flat"
    if ignored:
        skipped = "; ".join(f"{i['role']} {i['field']} {_fmt(i['prior'])} -> {_fmt(i['now'])}" for i in ignored)
        summary += f" (ignored, not movement: {skipped})"
    if not changed:
        clause = _coverage_clause(cov)
        if clause:
            summary = f"{summary} [{clause}]"
    return {"available": True, "moved": bool(changed), "delta_summary": summary, "changed": changed,
            "ignored": ignored}


def compute_outcome_delta(prior_doc: dict, now_doc: dict) -> dict:
    """Every source of the live file against the prior snapshot, plus the two flags the divergence test reads."""
    roles = now_doc.get("field_roles") or {}
    if not isinstance(roles, dict):
        raise ValueError(f"field_roles must be a mapping of source -> roles, got {roles!r}")
    prior_src, now_src = prior_doc.get("sources") or {}, now_doc.get("sources") or {}
    if not isinstance(prior_src, dict) or not isinstance(now_src, dict):
        raise ValueError("sources must be a mapping of source name -> fields")
    for side, src in (("prior", prior_src), ("live", now_src)):
        for name, fields in src.items():
            if fields is not None and not isinstance(fields, dict):  # None is a source left empty: not measured
                raise ValueError(f"sources.{name} ({side} file) must be a mapping of field -> value, got {fields!r}")
    sources = {name: compute_source_delta(prior_src.get(name), now_src.get(name), roles.get(name))
               for name in dict.fromkeys([*now_src, *prior_src])}
    notes = []
    if not now_src:
        notes.append("the live file has no sources mapping: nothing was measured")
    if not roles:
        notes.append("the live file declares no field_roles, so identity and window-counter fields are compared like "
                     "any other field and a box path or a window count can read as movement")
    return {"roles_declared": bool(roles), "sources": sources,
            "any_outcome_moved": any(s["moved"] for s in sources.values()),
            "any_source_available": any(s["available"] for s in sources.values()), "notes": notes}


def _load(path: str) -> dict:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: not a YAML mapping")
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Per-source delta of the live outcome-metrics.yaml against the last report's snapshot.")
    ap.add_argument("--now", required=True, help="the live outcome-metrics.yaml")
    ap.add_argument("--prior", help="the last report's snapshot of it; leave it out on a first report")
    args = ap.parse_args(argv)
    try:
        result = compute_outcome_delta(_load(args.prior) if args.prior else {}, _load(args.now))
    except (OSError, ValueError, yaml.YAMLError) as e:
        print(f"outcome_source_delta: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
