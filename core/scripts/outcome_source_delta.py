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
      windowed_signal: [<field>, ...]  # a count over window_hours that IS the source's signal, with no rate to carry it:
                                       # observable while the two samples share the window, turnover beyond it; its
                                       # current level is appended to the summary either way ()

A field named in neither list is OBSERVABLE, and a change in it is movement. With no `field_roles` every field is
observable, the behaviour this replaces, and the output says so rather than passing it off as a measurement.

A source may also carry a `coverage` block beside its fields (g-378-18112): the producer's own statement of what its
probes touch and what a FLAT reading is not. It is never a measured field — it is stripped before the walk — and on a
flat summary its clause is appended, so a leg that never observes the event a window holds (a git leg reading repo
presence only, on a window that holds merged PRs) no longer reads as "nothing happened". The clause names no source
and no key beyond `coverage` and its documented keys.

Scope: `moved`, then (since 2026-12-18) `substantive`, the baseline check and the divergence flag, which the report
used to work out by hand in Phase 2 step 12. Domain-free: the code consults no field name; the two cases above are the
measured ones.

`substantive` (guard-2306): "it moved" has two causes that read the same, something happened in the product, or the
measured population EMPTIED / REFILLED / the collector changed shape, which alters every field at once. Only a source
that `moved` can be substantive, and a move is a collection artifact when any of these holds (each one is printed as a
reason in delta_summary, so a suppressed move still says what changed and why it does not count):
  - the source is not comparable (it declares `windowed` or `windowed_signal` fields): the interval since the prior
    snapshot exceeds the file's `window_hours`, so the two samples share no member (guard-3461). Found during
    g-001-04 on 2026-08-11 (interval 46h38m against a 24h window, reported as "one additional green CI run") and
    again on 2026-09-11 (interval 51.1h, runs_total 23 -> 1, pass_rate 0.957 -> 1.0), which trips none of the field
    tests below: this test asks about the SAMPLE, they ask about a FIELD (guard-5947);
  - a windowed field (the source's own denominator: a run count, a row count) crossed zero in EITHER direction. Both are
    measured: ci 2 -> 0 silenced the warning on 2026-08-01 (g-001-04 run 74, 23 goals), ci 0 -> 6 on 2026-08-06 (55.8h
    window). With no `field_roles` the code cannot tell which field is the denominator, and this test does not run;
  - every non-identity field changed at once, there are at least two of them, and at least one landed on zero, null or
    empty. The two-field floor is ours: with one field "every field changed" holds for any move, and a rate that really
    fell to 0.0 is the product talking;
  - the source's shape changed: a field appeared or disappeared.

The baseline check (g-001-04, 2026-08-24). The report window starts at `last-report-timestamp` (`--since`); the delta is
taken against `last-outcome-snapshot.yaml` (`--prior`). Nothing makes them correspond, and when they do not the report
states a delta over the wrong interval while looking normal. Three ways they come apart:
  (1) a prior run wrote the timestamp and skipped the snapshot: Phase 4 step 3's `|| true` makes a skip, a failed cp and
      a success the same after the fact;
  (2) a sync-tier split: the timestamp is sync_tier `continuity` and the snapshot `machine_local` (session-manifest.yaml),
      so a multi-box agent reporting from box B diffs against box B's last local snapshot;
  (3) the inverse of (1): a prior run wrote the report and skipped the timestamp. This check cannot see it, since a stale
      `since` is earlier and the check passes harder the worse the defect is; confirming `since` against the report
      file's mtime and git log is the only detector (the step-12 comment this replaces named a "Phase 1 step 1b" for
      it, which the skill does not have). Measured 2026-09-22 (echo): marker 2026-09-21T12:40:31 against a report
      mtime of 2026-09-22T00:01:33, the marker 11.3h behind; reporting from it would have re-counted 11.6h of deltas.
Measured 2026-08-24 (foxtrot): a baseline taken Aug 21 03:53 against a timestamp of 2026-08-22T16:53:06, a 3-day
baseline presented as a 35-hour delta, cause (1).
The check reads the snapshot's MTIME, not its `updated_at`: `updated_at` is when the collector last wrote the live file,
so it is earlier than the timestamp on every healthy run (measured 20:00:07 against 20:23:35) and a check on it fires
always. The tolerance is 30 minutes: the snapshot is written at Phase 4 and the timestamp at Phase 5, so a healthy run
separates them by its own tail (measured 0s and 131s; a 60s tolerance fired on a correct baseline on 2026-09-16), and the
smallest real gap is one missed report cadence, 4h, while the foxtrot case was 37h. 131s < T < 14,400s, and T = 1800s
sits 13.7x above the first and 8x below the second (guard-3352). The mtime is trustworthy only while the snapshot has
one writer (agent-completion-report Phase 4, session-manifest.yaml, machine_local: guard-1504, rb-190); a second writer
voids the check. When it fires, the note is the first of `notes`, never a suppressed section (guard-2841).

Divergence (`--goals-completed N`): "UNMEASURABLE" when sources exist and none is comparable (g-306-756: a warning that
cannot be acted on is how a detector becomes noise); otherwise true when N >= 5 (the smallest window in which it is a
signal), at least one source was read (g-115-2394: every source read {} on both sides, so it fired falsely on every
5-goal window) and no source moved substantively. Without `--goals-completed` it is null.

Usage:
  py -3 core/scripts/outcome_source_delta.py --now <outcome-metrics.yaml> [--prior <last-outcome-snapshot.yaml>]
      [--since <last-report-timestamp>] [--goals-completed N] [--interval-hours H] [--now-time T] [--prior-mtime T]
With --prior, the interval is the time from the prior file's mtime to now unless --interval-hours gives it. Prints one
JSON object and exits 0. A file that cannot be read, a malformed `field_roles` or timestamp, or a source whose value is
not a mapping of fields exits 2 with the reason on stderr and prints no JSON: an unread file must never look like a flat
delta.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ABSENT = "(absent)"
ROLES = ("identity", "windowed")  # the roles that keep a field out of `changed`; `windowed_signal` stays observable
BASELINE_TOLERANCE_S = 1800  # see "The baseline check" above
DIVERGENCE_MIN_GOALS = 5


def _same(a, b) -> bool:
    """Equal values. A bool never equals a number, which Python's own == would let through (True == 1.0)."""
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _fmt(v) -> str:
    return v if isinstance(v, str) else json.dumps(v, default=str)


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _empty(v) -> bool:
    """Zero, null or empty: what a measured population that emptied leaves behind."""
    return v is None or (_number(v) and v == 0) or (isinstance(v, (str, list, dict)) and len(v) == 0)


def _collection_reasons(prior: dict, now: dict, role_of: dict, changed: list, ignored: list) -> list:
    """Why a move that happened is a collection artifact rather than an event, from the fields alone (guard-2306)."""
    reasons = []
    for row in ignored:
        p, n = row["prior"], row["now"]
        if row["role"] == "windowed" and _number(p) and _number(n) and (p == 0) != (n == 0):
            reasons.append(f"the window count {row['field']} crossed zero ({_fmt(p)} -> {_fmt(n)})")
    rows = changed + ignored
    appeared = [r["field"] for r in rows if r["prior"] == ABSENT]
    gone = [r["field"] for r in rows if r["now"] == ABSENT]
    if appeared or gone:
        parts = ([f"appeared {', '.join(appeared)}"] if appeared else []) + ([f"gone {', '.join(gone)}"] if gone else [])
        reasons.append(f"the source's shape changed ({'; '.join(parts)})")
    measured = [f for f in dict.fromkeys([*now, *prior]) if role_of.get(f) != "identity"]
    moved_fields = {r["field"]: r for r in rows}
    if (len(measured) >= 2 and all(f in moved_fields for f in measured)
            and any(_empty(moved_fields[f]["now"]) for f in measured)):
        reasons.append("every measured field changed at once and one landed on zero, null or empty")
    return reasons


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
                "changed": [], "ignored": [], "artifact_reasons": []}
    if not prior:
        return {"available": True, "moved": False, "delta_summary": "initial reading (no prior reading of this source)",
                "changed": [], "ignored": [], "artifact_reasons": []}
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
    reasons = _collection_reasons(prior, now, role_of, changed, ignored) if changed else []
    summary = "; ".join(f"{c['field']} {_fmt(c['prior'])} -> {_fmt(c['now'])}" for c in changed) or "flat"
    if ignored:
        skipped = "; ".join(f"{i['role']} {i['field']} {_fmt(i['prior'])} -> {_fmt(i['now'])}" for i in ignored)
        summary += f" (ignored, not movement: {skipped})"
    if not changed:
        clause = _coverage_clause(cov)
        if clause:
            summary = f"{summary} [{clause}]"
    return {"available": True, "moved": bool(changed), "delta_summary": summary, "changed": changed,
            "ignored": ignored, "artifact_reasons": reasons}


def compute_outcome_delta(prior_doc: dict, now_doc: dict, interval_hours: float | None = None,
                          goals_completed: int | None = None) -> dict:
    """Every source of the live file against the prior snapshot, plus the flags the divergence test reads.

    When `interval_hours` is given and the live file declares `window_hours`, each source whose `field_roles`
    carry `windowed` or `windowed_signal` fields is marked `comparable: false` when
    `interval_hours > window_hours` — the two samples share no member, so a windowed delta is window turnover, not
    movement (guard-3461). Sources without them, or when no interval is given, are `comparable: true` (the default,
    preserving prior behaviour).
    """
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
    window_hours = now_doc.get("window_hours")
    if not isinstance(window_hours, (int, float)) or window_hours <= 0:
        window_hours = None  # a missing or malformed window_hours means no windowed-source test
    sources = {name: compute_source_delta(prior_src.get(name), now_src.get(name), roles.get(name))
               for name in dict.fromkeys([*now_src, *prior_src])}
    # Mark comparability: a source with windowed fields is not comparable when the interval exceeds the window.
    notes = []
    for name, src_delta in sources.items():
        source_roles = roles.get(name) or {}
        signal = _role_fields(source_roles, "windowed_signal")
        has_windowed = bool(source_roles.get("windowed") or signal)
        if has_windowed and interval_hours is not None and window_hours is not None:
            comparable = interval_hours <= window_hours
            src_delta["comparable"] = comparable
            if not comparable:
                notes.append(f"source '{name}': interval {interval_hours}h exceeds window_hours {window_hours}h — "
                             f"windowed fields are window turnover, not movement (guard-3461)")
        else:
            src_delta["comparable"] = True
        now_fields = now_src.get(name) or {}
        level = ", ".join(f"{f} {_fmt(now_fields[f])}" for f in sorted(signal) if f in now_fields)
        if level:  # a count is shown even when it is not movement: otherwise "flat" reads as "nothing happened"
            span = f" over the last {window_hours}h" if window_hours else ""
            src_delta["delta_summary"] += f" [now: {level}{span}]"
    for src_delta in sources.values():
        reasons = src_delta.pop("artifact_reasons")
        if src_delta["moved"] and not src_delta["comparable"]:
            reasons.insert(0, f"not comparable: the interval exceeds window_hours {window_hours}h, so the two samples "
                              "share no member (guard-3461)")
        src_delta["artifact_reasons"] = reasons
        src_delta["substantive"] = src_delta["moved"] and not reasons
        if reasons:
            src_delta["delta_summary"] += f" -- not substantive: {'; '.join(reasons)}"
    if not now_src:
        notes.append("the live file has no sources mapping: nothing was measured")
    if not roles:
        notes.append("the live file declares no field_roles, so identity and window-counter fields are compared like "
                     "any other field and a box path or a window count can read as movement")
    any_available = any(s["available"] for s in sources.values())
    any_substantive = any(s["substantive"] for s in sources.values())
    any_comparable = not sources or any(s["comparable"] for s in sources.values())
    if goals_completed is None:
        divergence = None
    elif not any_comparable:
        divergence = "UNMEASURABLE"
    else:
        divergence = goals_completed >= DIVERGENCE_MIN_GOALS and any_available and not any_substantive
    return {"roles_declared": bool(roles), "sources": sources,
            "any_outcome_moved": any(s["moved"] for s in sources.values()),
            "any_substantive_move": any_substantive, "any_comparable_source": any_comparable,
            "any_source_available": any_available, "goals_completed": goals_completed, "divergence": divergence,
            "notes": notes}


def _parse_time(text: str, what: str) -> datetime:
    """An ISO-8601 timestamp as naive UTC, the repo's convention (a value with an offset is converted)."""
    try:
        t = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{what}: not an ISO-8601 timestamp: {text!r}") from None
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


def baseline_timing(snapshot_mtime: datetime | None, since: datetime | None, now: datetime,
                    interval_hours: float | None = None) -> dict:
    """The interval since the prior snapshot and the baseline check (see "The baseline check" above)."""
    if interval_hours is None and snapshot_mtime is not None:
        interval_hours = round((now - snapshot_mtime).total_seconds() / 3600.0, 2)
    note = None
    if snapshot_mtime is not None and since is not None:
        gap = (since - snapshot_mtime).total_seconds()
        if gap > BASELINE_TOLERANCE_S:
            note = (f"baseline snapshot was TAKEN {snapshot_mtime.isoformat(timespec='seconds')} but the report window "
                    f"starts {since.isoformat(timespec='seconds')} -- a prior run wrote the timestamp and skipped the "
                    f"snapshot, so this delta spans {gap / 3600.0:.1f} extra hours and OVER-STATES movement")
    iso = lambda t: t.isoformat(timespec="seconds") if t else None  # noqa: E731
    return {"snapshot_mtime": iso(snapshot_mtime), "since": iso(since), "now": iso(now),
            "interval_hours": interval_hours, "baseline_age_note": note}


def _load(path: str) -> dict:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: not a YAML mapping")
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Per-source delta of the live outcome-metrics.yaml against the last report's snapshot.")
    ap.add_argument("--now", required=True, help="the live outcome-metrics.yaml")
    ap.add_argument("--prior", help="the last report's snapshot of it; leave it out on a first report")
    ap.add_argument("--interval-hours", type=float, help="hours since the prior snapshot, overriding the one taken "
                    "from the prior file's mtime; when the live file declares window_hours, a source with windowed "
                    "fields is marked comparable=false when interval_hours > window_hours (guard-3461)")
    ap.add_argument("--since", help="the report window's start (last-report-timestamp); with --prior, runs the "
                    "baseline check")
    ap.add_argument("--goals-completed", type=int, help="goals completed in the window; sets divergence")
    ap.add_argument("--now-time", help="the time to measure the interval to (default: now, UTC)")
    ap.add_argument("--prior-mtime", help="the prior snapshot's mtime, overriding the file's own")
    args = ap.parse_args(argv)
    try:
        prior_doc = _load(args.prior) if args.prior else {}
        now_time = (_parse_time(args.now_time, "--now-time") if args.now_time
                    else datetime.now(timezone.utc).replace(tzinfo=None))
        since = _parse_time(args.since, "--since") if args.since else None
        mtime = None
        if args.prior:
            mtime = (_parse_time(args.prior_mtime, "--prior-mtime") if args.prior_mtime else
                     datetime.fromtimestamp(Path(args.prior).stat().st_mtime, timezone.utc).replace(tzinfo=None))
        timing = baseline_timing(mtime, since, now_time, args.interval_hours)
        result = compute_outcome_delta(prior_doc, _load(args.now), interval_hours=timing["interval_hours"],
                                       goals_completed=args.goals_completed)
        result["timing"] = timing
        if timing["baseline_age_note"]:
            result["notes"].insert(0, timing["baseline_age_note"])
    except (OSError, ValueError, yaml.YAMLError) as e:
        print(f"outcome_source_delta: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
