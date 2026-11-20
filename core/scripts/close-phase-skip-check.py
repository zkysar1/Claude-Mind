#!/usr/bin/env python3
"""close-phase-skip-check.py — the I/O half of the close-phase skip check.

Gathers the population and the two oracles, hands them to the pure
`close_phase_skip.decide()`, and renders. Every read lives here; every decision
lives there (g-115-8219).

  Bash: py -3 core/scripts/close-phase-skip-check.py [--json] [--limit N]

Exit codes -- a DETECTOR, so a finding is not an error:
  0  ran (clean, findings, or not-applicable) — read `status` for the verdict
  2  could not run (no agent/SID binding, store unreadable)

The predicate it calls is `loop-state-bump-counters.py --verify-counted-many`,
the batch twin added for this sweep (g-115-8219). It answers N membership
questions from ONE read: measured 1.19s for 25 goals against 27.7s for the same
25 through the single-goal mode's one-process-per-goal shape — a 23x difference
that decides whether a loop-entry lane is affordable at all.

Batch was worth adding for a second reason beyond speed. The single-goal mode
collapses "counted" and "indeterminate" into rc 0 (deliberate upstream: a torn
WM read must not trigger a spurious re-fire), so a caller using it CANNOT see a
torn read — an unreadable WM would arrive as health, and this check would report
a clean sweep for exactly the reason it exists to catch, one level up. The batch
mode reports `indeterminate` as its own field, so that blind spot is closed
rather than merely documented.

Agreement between the two modes was verified per-id before switching, not
assumed: 4 ids, batch counted/absent matching single-goal rc 0/0/1/1 exactly.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import close_phase_skip as cps  # noqa: E402
from _runtime_bash import BASH as _BASH  # noqa: E402

_BUMP = _HERE / "loop-state-bump-counters.py"
# The window is deliberately SMALL. The actionable question this lane answers is
# "did the close that just happened land?" -- an uncounted MOST-RECENT close is
# repairable right now (zeta repaired 186->187 by hand, commit 4516c06f); older
# ones are historical and mostly not. It also matches the shape the goal itself
# proposed: "comparing the LAST CLOSED GOAL ID against the counter's last
# advance". Measured on the incident session (zeta, SID bde2c353, 118 closes):
# 11 were uncounted, so an unbounded window would report 11 standing findings on
# EVERY iteration -- a lane people learn to ignore, which is worse than no lane.
# `--limit` opens the backlog view for anyone who wants it, and `bound_excluded`
# always reports what the window hid (never a silent top-N).
_DEFAULT_LIMIT = 5


def _role_signals(agent, sid, project_root):
    """(role, signals) — TWO independent signals, OR'd, and both reported.

    `BODY_ROLE` is the env var the PreToolUse bash hook injects (the predicate
    iteration-open.py, precheck-medium-battery.py and agent-watchdog.py all
    read). The forked-WM file is the predicate worker-loop Phase -0 and
    capture_fast_lane.is_worker_body use. Neither is reimplemented here; both
    are one-line reads of established signals.

    OR'd because each fails toward "reducer" when its signal is simply missing
    (an unset env var, an unreadable dir), and a missed worker is the noisy
    direction: the check would then fire on every one of that worker's closes.
    Both are reported so a wrong not-applicable is diagnosable instead of
    silent (guard-1922: a check whose substrate is unreadable must say so).
    """
    by_env = (os.environ.get("BODY_ROLE") or "").strip().lower() == "worker"
    by_wm = False
    if agent and sid:
        try:
            by_wm = (project_root / "agents" / agent / "sessions" / sid
                     / "working-memory.yaml").is_file()
        except OSError:
            by_wm = False
    return ("worker" if (by_env or by_wm) else "reducer",
            {"body_role_env": by_env, "forked_wm_file": by_wm})


def _closed_this_session(store_path, sid, limit, agent):
    """Goals this SESSION closed, most recent first, bounded by `limit`.

    Scoped by `completed_by_sid` because counted_goals_this_session is
    session-scoped: comparing a wider population against it would flag goals the
    list never claimed to contain. Returns (population, total_matching) so the
    bound is REPORTED and never silent (a top-N that hides its remainder reads
    as "covered everything" when it did not).
    """
    total = 0
    rows = []
    foreign = 0
    with store_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue  # one torn line must not blind the whole sweep
            for g in (rec.get("goals") or []):
                if not isinstance(g, dict) or g.get("completed_by_sid") != sid:
                    continue
                # Scope by AGENT as well as SID. The membership oracle resolves
                # the WM as THIS agent (wm.wm_path()), so a population closed by
                # a DIFFERENT agent would be compared against the wrong counted
                # list and every row would read uncounted -- a confident, wholly
                # wrong "N of N skipped". Measured while validating this check:
                # pointed at another agent's SID it reported 118 of 118 against a
                # true value of 11. The hook injects MIND_AGENT and MIND_SID
                # together so this should not arise in production, but a checker
                # that answers confidently from mismatched stores is the exact
                # defect class this whole lane exists to detect.
                if agent and g.get("completed_by") and g.get("completed_by") != agent:
                    foreign += 1
                    continue
                total += 1
                rows.append({"id": g.get("id"),
                             "completed_at": g.get("completed_at") or "",
                             "hypothesis_id": g.get("hypothesis_id")})
    rows.sort(key=lambda r: r["completed_at"], reverse=True)
    return rows[:limit], total, foreign


def _bump_failures(agent, project_root):
    """goal_ids in loop-state-bump-failures.jsonl — the ledger that discriminates
    'the bump no-op'd' from 'the phase never ran'.

    ONE writer (iteration-close.sh:2113) and, before this script, ZERO readers.
    Absent/empty is the normal case and means no bump has been OBSERVED to
    no-op — not that none could.
    """
    p = project_root / "agents" / agent / "session" / "loop-state-bump-failures.jsonl"
    out = set()
    if not p.is_file():
        return out
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("event") == "bump_noop_detected" and rec.get("goal_id"):
                out.add(rec["goal_id"])
    except OSError:
        pass  # an unreadable ledger costs discrimination, never the sweep
    return out


def _membership_oracle(goal_ids):
    """Build the membership callable from ONE batch call to the SHIPPED predicate.

    Never a reimplementation of it (guard-2676): the component owns the retry
    read, the torn-read conservatism and the shape of loop_state. This resolves
    the whole population in a single process and hands `decide()` a dict lookup,
    so the pure decision half keeps its callable interface and pays no I/O.

    Every failure mode here resolves to INDETERMINATE, never to COUNTED. An
    oracle that could not answer must not be able to render as health — that
    substitution is the exact defect this check exists to detect.
    """
    if not goal_ids:
        return lambda _g: cps.INDETERMINATE
    try:
        proc = subprocess.run(
            [sys.executable, str(_BUMP), "--verify-counted-many", *goal_ids],
            capture_output=True, text=True, timeout=60,
        )
        payload = json.loads(proc.stdout)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError, ValueError):
        return lambda _g: cps.INDETERMINATE
    if payload.get("indeterminate"):
        return lambda _g: cps.INDETERMINATE
    counted = set(payload.get("counted") or [])
    return lambda g: cps.COUNTED if g in counted else "absent"


# One changelog line: "[TS] AGENT edit FILE (N lines) — OPERATION".
# The em-dash tail is the operation; its vocabulary (measured over a live
# window: 4,464 rows) is claim | release | complete-by | add-goal |
# update-goal <field>, plus `update-goal-fields <a,b,c>` since the close-time
# writes were batched (): ONE row whose field token is a
# comma-joined list, where the unbatched writer logged one row per field
# (; 130 of 368,692 rows in the 2026-10-17 snapshot).
_CL_LINE = re.compile(
    r"^\[(?P<ts>[^\]]+)\]\s+(?P<agent>\S+)\s+\S+\s+\S+.*?\s+[—-]\s+"
    r"(?P<op>claim|release|complete-by|add-goal|update-goal(?:-fields)?)\s+"
    r"(?P<gid>g-\d+-\d+)(?:\s+(?P<field>\S+))?\s*$"
)


def _rows_from_line(line):
    """One changelog line -> the rows it records for its goal, or [] when it is
    not a goal operation. The classifier reads ONE vocabulary, so a batched
    `update-goal-fields <id> a,b,c` row expands to the `update-goal <id> <field>`
    rows the unbatched writer logged, one per field, all at the batched row's
    timestamp. Whole comma-separated fields only: no lazy match (guard-3338)."""
    m = _CL_LINE.match(line.strip())
    if not m:
        return []
    base = {"gid": m.group("gid"), "ts": m.group("ts"), "agent": m.group("agent")}
    if m.group("op") == "update-goal-fields":
        return [dict(base, op="update-goal", field=f)
                for f in (m.group("field") or "").split(",") if f]
    return [dict(base, op=m.group("op"), field=m.group("field"))]


_CHANGELOG = _HERE / "changelog-read.sh"
# Deep enough to reach a drained row's ORIGINAL claim (measured: one drain
# disposed work executed 9 days earlier), bounded so the read stays affordable
# on a per-iteration lane. A TIME window, not a row count: changelog-read.sh has
# no --limit (it silently dropped one until ), and a 20000-row tail
# reached only ~4 days at the measured ~5k rows/day, short of the 9-day need.
_CHANGELOG_SINCE = "14d"


_PIPELINE_READ = _HERE / "pipeline-read.sh"


def _hypothesis_resolution(hypothesis_id):
    """The pipeline's own resolution stamp for one hypothesis, or None.

    `{resolved_at, resolved_by}` is what the pipeline write path stamps when a
    hypothesis is resolved (`_stamp_resolution_provenance`, mind_api/src/world/
    pipeline_write.py; never overwritten) — the durable record of the work a
    resolver goal's close is only the bookkeeping for. A record resolved before
    that stamp existed carries neither field and reads as None. Read through the
    canonical wrapper (guard-2676). FAIL-OPEN TO None, WHICH IS THE FINDING SIDE:
    an unreadable, unresolved or unparseable record never suppresses a report.
    """
    try:
        proc = subprocess.run([_BASH, str(_PIPELINE_READ), "--id", hypothesis_id],
                              capture_output=True, text=True, timeout=40)
        rec = json.loads(proc.stdout)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError, ValueError):
        return None
    if isinstance(rec, list):
        rec = rec[0] if rec else None
    if (not isinstance(rec, dict) or rec.get("stage") not in ("resolved", "archived")
            or not rec.get("resolved_at")):
        return None
    return {"resolved_at": rec["resolved_at"], "resolved_by": rec.get("resolved_by")}


def _close_path_oracle(goal_ids, agent, hypothesis_ids=None):
    """callable(goal_id) -> a close_phase_skip.PATH_* verdict.

    Reads the changelog ONCE through its canonical wrapper (guard-2676 — never
    a hand-rolled read of the store) and buckets every row naming a goal under
    test.

    `hypothesis_ids` maps a hypothesis RESOLVER goal to its hypothesis. It is
    handed to the classifier as a LAZY callable, so the pipeline is read only for
    a close whose changelog shape already matches (cause 11) — normally none.

    FAIL-OPEN TO `UNCLASSIFIED`, WHICH IS THE FINDING SIDE. If the changelog
    cannot be read or parsed, every uncounted close stays a finding and this
    check behaves exactly as it did before the classifier existed. A read
    failure must never be able to SUPPRESS a report — that is the direction in
    which a mistake is invisible.
    """
    ids = {g for g in (goal_ids or []) if g}
    if not ids:
        return lambda _g: cps.PATH_UNCLASSIFIED
    rows = {g: [] for g in ids}
    try:
        proc = subprocess.run(
            [_BASH, str(_CHANGELOG), "--since", _CHANGELOG_SINCE],
            capture_output=True, text=True, timeout=120,
        )
        for line in (proc.stdout or "").splitlines():
            for row in _rows_from_line(line):
                if row["gid"] in ids:
                    rows[row.pop("gid")].append(row)
    except (subprocess.SubprocessError, OSError):
        return lambda _g: cps.PATH_UNCLASSIFIED
    for g in rows:
        rows[g].sort(key=lambda r: r["ts"])
    hyp = hypothesis_ids or {}

    def _verdict(g):
        hid = hyp.get(g)
        return cps.classify_close_path(
            rows.get(g) or [], agent,
            resolution=(lambda: _hypothesis_resolution(hid)) if hid else None)
    return _verdict


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="emit the report as JSON")
    ap.add_argument("--limit", type=int, default=_DEFAULT_LIMIT,
                    help=f"most-recent closes to check (default {_DEFAULT_LIMIT})")
    args = ap.parse_args(argv)

    agent = (os.environ.get("MIND_AGENT") or "").strip()
    sid = (os.environ.get("MIND_SID") or "").strip()
    project_root = _HERE.parent.parent

    if not agent or not sid:
        msg = {"error": "no_binding", "agent": agent or None, "sid": sid or None,
               "hint": "MIND_AGENT and MIND_SID are injected by the PreToolUse "
                       "bash hook; without them the session-scoped population "
                       "cannot be built and a silent empty sweep would read as "
                       "clean"}
        print(json.dumps(msg) if args.json else f"close-phase-skip: cannot run — {msg['hint']}",
              file=sys.stderr)
        return 2

    role, signals = _role_signals(agent, sid, project_root)

    if role == "worker":
        report = cps.decide([], lambda _g: cps.INDETERMINATE, role="worker")
    else:
        try:
            sys.path.insert(0, str(_HERE))
            from _paths import WORLD_DIR
            store = WORLD_DIR / "aspirations.jsonl"
            population, total, foreign = _closed_this_session(
                store, sid, args.limit, agent)
        except Exception as exc:  # noqa: BLE001 — an unreadable store is rc=2, not a clean sweep
            print(json.dumps({"error": "store_unreadable", "detail": str(exc)})
                  if args.json else f"close-phase-skip: store unreadable — {exc}",
                  file=sys.stderr)
            return 2
        gids = [r["id"] for r in population if r.get("id")]
        oracle = _membership_oracle(gids)
        hypotheses = {r["id"]: r["hypothesis_id"] for r in population
                      if r.get("id") and r.get("hypothesis_id")}
        report = cps.decide(population, oracle,
                            _bump_failures(agent, project_root), role="reducer",
                            close_path=_close_path_oracle(gids, agent, hypotheses))
        report["population_total_this_session"] = total
        report["population_bound"] = args.limit
        if foreign:
            # Do not silently drop them: a SID that names another agent's
            # session means the binding is inconsistent, and the sweep saw only
            # part of what that SID closed.
            report["foreign_agent_closes_excluded"] = foreign
            report["completeness"] = "partial"
        if total > len(population):
            report["bound_excluded"] = total - len(population)
            report["completeness"] = "partial"  # a hidden remainder is not complete

    report["agent"] = agent
    report["sid"] = sid
    report["role"] = role
    report["role_signals"] = signals

    if args.json:
        print(json.dumps(report))
    else:
        print(cps.render(report))
        if report.get("bound_excluded"):
            print(f"  BOUND: {report['bound_excluded']} older close(s) this session "
                  f"not checked (--limit {args.limit}) — re-run with a higher limit "
                  f"to cover them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
