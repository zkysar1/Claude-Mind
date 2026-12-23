#!/usr/bin/env python3
"""weakness-signals.py — windowed weakness-signal computation ().

The ONE writer of weakness-report.yaml for /reflect --full-cycle Step 5.55
(core/config/reflect-modes/full-cycle.md). The model keeps the judgement
(which weaknesses, matches, severity, goals) and hands its result to
--update-weaknesses (below), which writes `weaknesses`. Why the step is shaped
this way: core/config/rationale/weakness-analysis.md

--update-weaknesses FILE|- (item 404 of the LLM-reduction inventory) is a
SEPARATE run: it reads no store, calls no wrapper and never touches
signal_baseline, last_analyzed or analysis_count. FILE is JSON:
    {"confirm": ["wk-003"],
     "add": [{"type", "description", "evidence", "severity", "goal_id"?}],
     "set_goal": {"wk-007": "g-115-NNNN"}}
It re-loads the report and makes the writes the step made by hand: each
`confirm` id gets last_confirmed = now and times_confirmed += 1; each `add`
entry is appended under an id made from its birth time (wk-20261222T133328),
first_detected = last_confirmed = now, times_confirmed 1, status active and
remediation {proposed: null, applied: null, goal_id: <its goal_id or null>};
each `set_goal` id gets remediation.goal_id. It prints the ids it assigned. It
validates everything before it writes, in one atomic write: an unreadable FILE
or a malformed entry exits 2, an unparseable report (or a `weaknesses` that is
not a list) exits 3, an unknown, duplicated or already-goaled id, or an `add`
that is already there as an active entry, exits 1, a failed write exits 4. On
any of these nothing is written.

Computes the Step 5.55 guardrail + pattern-signature weakness signals
over a WINDOW (delta since the last weakness analysis) instead of lifetime
counters, which stop discriminating on a mature store (127/722 guardrails
matched the lifetime `times_active >= 3` threshold; guard-054 sat at 3520
because the precheck guardrail-check mass-matches ~58 rules every iteration).

Baseline lives in the agent's existing `weakness-report.yaml` under a
`signal_baseline:` section (no new agent-dir top-level file — L1-clean; same
advisory-ratchet shape as meta/audit-baselines.yaml):

    signal_baseline:
      captured_at: "2026-07-10T23:00:00"
      guardrail_times_active: {guard-001: 3520, ...}
      signature_outcomes: {sig-20: {total: 3, confirmed: 3}, ...}

First run (no baseline) SEEDS the baseline and emits no windowed signals —
verdict mirrors audit-baselines.md "seeded". Subsequent runs compute deltas.

Discrimination rule (guardrails): ambient mass-matched guards all gain roughly
the same delta per window, so a guard is a SIGNAL only when its delta is BOTH
absolutely material (>= --min-delta, default 3) AND distinguishable from the
ambient level (>= ambient-mult x median of nonzero deltas, default 2.0), AND
ranks in the top --top-k (default 5) by delta.

NOTE (g-115-2141 retirement, re-applied by g-115-2470): the guardrail_signals
output is computed and baselined here but NOT consumed by /reflect Step 5.55 —
times_active increments on keyword scans, so even a windowed delta carries no
genuine-fire information. Computation stays for baseline/schema continuity and
a clean future re-add (re-add condition: a real-fires field distinct from
keyword-scan matches). See core/config/rationale/weakness-analysis.md.

Signature rule: window accuracy = delta_confirmed/delta_total when
delta_total >= --min-sig-outcomes (default 3); signal when < --max-accuracy
(default 0.70). Entities created after the baseline use lifetime values (their
lifetime IS the window).

Schema gates (rb-245): before the signature/guardrail computation the script
runs `audit-schema-gate.sh` on pattern-signatures.jsonl
(outcome_stats.accuracy,outcome_stats.total) and guardrails.jsonl
(utilization.times_active). A gate that does not pass drops both windowed
sources for this run, leaves signal_baseline as it was, and says so in `notes`.

Backpressure source: `meta-backpressure.sh status` rollback_history rows whose
`rolled_back_at` (the ONLY timestamp key on a rollback row; guard-3459) falls in
the last --window-days (default 14). Rows less than --event-gap-seconds (default
60) apart chain into ONE event, and the source emits one signal per EVENT, not
per row: three rows five seconds apart are one batch rollback. Rows with no
`rolled_back_at`, or one that is not a timestamp, are counted, never signalled.

Experience source: `experience-read.sh --recent` (default 20). Reports how many
records carry `relative_advantage`. When none does the field is reported ABSENT
(`field_absent: true`, `negative: null`), not as "0 negative experiences"; when
it is present, >= 3 values below -0.1 cluster by category and a category with
>= 2 is a signal.

Run counters: every run that writes the report (not --no-baseline-update, not an
unparseable report) sets `last_analyzed` and adds 1 to `analysis_count` in the
same atomic write as signal_baseline. Call it ONCE per pass: a second call
advances the window again (spending the signal) and counts a second analysis.

Output (JSON): seeded, signals[] (the consumed union: signature signals, one
per backpressure event, experience clusters), n_signals, signature_signals[],
backpressure {status, rows_total, rows_in_window, rows_missing_rolled_back_at,
rows_unparseable_rolled_back_at, events}, backpressure_signals[], experience
{status, records, relative_advantage_present, field_absent, negative, signals},
guardrail_signals[] (computed, NOT consumed), window_start, baseline_updated,
counters_updated, analysis_count, last_analyzed, notes, weaknesses (the
report's list as loaded; null, never [], when the report is unparseable or the
key is not a list) and needs_goal (ids of HIGH, active weaknesses with no
remediation.goal_id; null when weaknesses is null). A read that fails
(non-zero exit, non-JSON, wrong shape) sets that source's status to
"unreadable" and adds a `notes` line; it is never reported as zero.

Fail-open: missing stores or a malformed report yield empty signals plus a
`notes` entry — never a crash, never blocks /reflect. Direct store reads are
sanctioned here (scripts layer — same precedent as retrieval_utility_report.py).
The two daemon-only stores are read through their wrappers via an injectable
`run` (tests pass a fake; nothing here reaches a daemon under test).
"""

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

SCHEMA_GATES = (
    ("pattern-signatures.jsonl", "outcome_stats.accuracy,outcome_stats.total"),
    ("guardrails.jsonl", "utilization.times_active"),
)
EXPERIENCE_NEGATIVE = -0.1   # relative_advantage below this is a negative experience
EXPERIENCE_MIN_NEGATIVE = 3  # fewer negatives than this: no clustering
EXPERIENCE_MIN_CLUSTER = 2   # a category needs this many negatives to signal


def default_run(cmd):
    """(rc, stdout, stderr) of one wrapper call, run from the project root."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           cwd=str(PROJECT_ROOT), timeout=300)
        return p.returncode, p.stdout, p.stderr
    except Exception as ex:  # a launch failure is a failed read, not a crash
        return 127, "", str(ex)


def _call(run, script, *args):
    try:
        from _runtime_bash import bash_cmd
        return run(bash_cmd(script, *args))
    except Exception as ex:
        return 127, "", str(ex)


def _why(rc, out, err):
    tail = (err or out or "").strip().splitlines()
    return "rc=%s %s" % (rc, tail[-1] if tail else "")


def read_json(run, script, *args):
    """(data, error): parsed stdout of one wrapper, or None and the reason."""
    rc, out, err = _call(run, script, *args)
    name = Path(script).name
    if rc != 0:
        return None, "%s %s" % (name, _why(rc, out, err))
    try:
        return json.loads(out or ""), None
    except ValueError:
        return None, "%s output is not JSON" % name


def run_schema_gates(run, world: Path):
    """List of failure lines; empty when every rb-245 gate passed."""
    failures = []
    for store, fields in SCHEMA_GATES:
        rc, out, err = _call(run, "core/scripts/audit-schema-gate.sh",
                             "--jsonl-path", (world / store).as_posix(),
                             "--field-names", fields)
        if rc == 0:
            continue
        why = _why(rc, out, err)
        try:
            verdict = json.loads(out or "")
            if isinstance(verdict, dict) and verdict.get("fields_missing"):
                why = "rc=%s missing %s" % (rc, ",".join(verdict["fields_missing"]))
        except ValueError:
            pass
        failures.append("audit-schema-gate %s [%s] did not pass (%s)" % (store, fields, why))
    return failures


def _parse_ts(value):
    """Naive local datetime, or None when the value is not a timestamp."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def compute_backpressure(rows, now, window_days, gap_seconds):
    """(stats, signals): rollback rows in the window, chained into events."""
    stats = {"status": "ok", "rows_total": len(rows), "rows_in_window": 0,
             "rows_missing_rolled_back_at": 0, "rows_unparseable_rolled_back_at": 0,
             "events": 0, "window_days": window_days, "event_gap_seconds": gap_seconds}
    cutoff = now - timedelta(days=window_days)
    dated = []
    for row in rows:
        raw = row.get("rolled_back_at") if isinstance(row, dict) else None
        if raw is None or raw == "":
            stats["rows_missing_rolled_back_at"] += 1
            continue
        ts = _parse_ts(raw)
        if ts is None:
            stats["rows_unparseable_rolled_back_at"] += 1
            continue
        if ts >= cutoff:
            dated.append((ts, row))
    dated.sort(key=lambda p: p[0])
    stats["rows_in_window"] = len(dated)
    events = []
    for ts, row in dated:
        if events and (ts - events[-1]["_last"]).total_seconds() < gap_seconds:
            ev = events[-1]
        else:
            ev = {"_first": ts, "rows": []}
            events.append(ev)
        ev["_last"] = ts
        ev["rows"].append(row)
    signals = []
    for ev in events:
        targets = sorted({"%s::%s" % (r.get("strategy_file"), r.get("field"))
                          for r in ev["rows"]})
        signals.append({"source": "backpressure_rollback",
                        "event_start": ev["_first"].isoformat(timespec="seconds"),
                        "event_end": ev["_last"].isoformat(timespec="seconds"),
                        "n_rows": len(ev["rows"]),
                        "meta_change_ids": [r.get("meta_change_id") for r in ev["rows"]],
                        "targets": targets})
    stats["events"] = len(signals)
    return stats, signals


def compute_experience(records):
    """Field presence of relative_advantage, and category clusters when it exists."""
    present = [r for r in records if r.get("relative_advantage") is not None]
    numeric = [r for r in present if isinstance(r["relative_advantage"], (int, float))
               and not isinstance(r["relative_advantage"], bool)]
    stats = {"status": "ok", "records": len(records),
             "relative_advantage_present": len(present),
             "relative_advantage_non_numeric": len(present) - len(numeric),
             "field_absent": bool(records) and not present,
             "negative": None, "signals": []}
    if not present:
        return stats  # never measured: absent, not "0 negative"
    negative = [r for r in numeric if r["relative_advantage"] < EXPERIENCE_NEGATIVE]
    stats["negative"] = len(negative)
    if len(negative) >= EXPERIENCE_MIN_NEGATIVE:
        by_cat = {}
        for r in negative:
            by_cat.setdefault(r.get("category") or "(none)", []).append(r.get("id"))
        for cat in sorted(by_cat):
            ids = by_cat[cat]
            if len(ids) >= EXPERIENCE_MIN_CLUSTER:
                stats["signals"].append({"source": "experience_cluster", "category": cat,
                                         "count": len(ids), "experience_ids": ids})
    return stats


def _read_jsonl(path: Path):
    entries = []
    if not path.is_file():
        return entries
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def _load_report(path: Path):
    """Absent file -> {}. Present-but-unparseable -> None (caller MUST NOT
    rewrite the file: a corrupt-but-recoverable report would be clobbered
    with only signal_baseline — fresh-eyes F-1, g-115-1905)."""
    if not path.is_file() or yaml is None:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_report(path: Path, report: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(report, f, default_flow_style=False, sort_keys=False,
                           allow_unicode=True)
        os.replace(tmp, str(path))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


AMBIENT_MIN_COHORT = 6  # below this many movers there is no "ambient" to filter


def _times_active(rec, counters=None):
    """`times_active` for one record — sidecar-aware ().

    `counters` is a PARAMETER rather than a load because this module imports
    stdlib alone at module scope (its only `_paths` use is a lazy sys.path
    insert further down); the seam resolves WORLD_DIR at import. Default None
    => embedded read, byte-identical to pre-seam behaviour.

    Silent-blanking is the failure mode to keep in view. Every signal here is a
    DELTA against a baseline, so once the writer lands and `times_active` moves
    to the sidecar, a frozen embedded read does not report a wrong number — it
    reports `now == base` for every guardrail, every delta collapses to 0, and
    the whole weakness-signal lane goes quiet while looking perfectly healthy.
    An empty signal set is indistinguishable from "nothing is firing".
    """
    if counters:
        from _utilization_store import utilization_of as _uo
        return (_uo(rec, counters).get("times_active")) or 0
    return ((rec.get("utilization") or {}).get("times_active")) or 0


def compute_guardrail_signals(guards, baseline_map, min_delta, ambient_mult, top_k,
                              counters=None):
    """Windowed guardrail deltas -> discriminating subset.

    The ambient-mult filter exists to exclude the mass-matched cohort (the
    precheck guardrail-check moves ~58 guards by the same amount every
    iteration). With fewer than AMBIENT_MIN_COHORT movers there is no cohort
    to be ambient against, so any delta >= min_delta is discriminating on its
    own (fixes the sole-mover edge: one new guard firing 40x was suppressed
    by 2x the median of itself).
    """
    deltas = []
    for g in guards:
        if g.get("status") not in (None, "active"):
            continue
        gid = g.get("id")
        if not gid:
            continue
        now = _times_active(g, counters)
        base = baseline_map.get(gid, 0)  # new-since-baseline: lifetime IS the window
        delta = now - base
        if delta > 0:
            deltas.append({"id": gid, "delta": delta, "times_active": now,
                           "rule_head": (g.get("rule") or "")[:80]})
    if not deltas:
        return [], 0
    nonzero = [d["delta"] for d in deltas]
    median_delta = statistics.median(nonzero)
    if len(nonzero) < AMBIENT_MIN_COHORT:
        threshold = float(min_delta)
    else:
        threshold = max(min_delta, ambient_mult * median_delta)
    deltas.sort(key=lambda d: d["delta"], reverse=True)
    signals = [dict(d, window_threshold=round(threshold, 2),
                    median_delta=median_delta)
               for d in deltas[:top_k] if d["delta"] >= threshold]
    return signals, median_delta


def compute_signature_signals(sigs, baseline_map, min_outcomes, max_accuracy):
    """Windowed signature accuracy -> low-accuracy subset."""
    signals = []
    for s in sigs:
        if s.get("status") not in (None, "active"):
            continue
        sid = s.get("id")
        if not sid:
            continue
        stats = s.get("outcome_stats") or {}
        total = stats.get("total") or 0
        confirmed = stats.get("confirmed") or 0
        base = baseline_map.get(sid) or {}
        d_total = total - (base.get("total") or 0)
        d_confirmed = confirmed - (base.get("confirmed") or 0)
        if d_total >= min_outcomes:
            acc = d_confirmed / d_total
            if acc < max_accuracy:
                signals.append({"id": sid, "name": (s.get("name") or "")[:80],
                                "window_total": d_total,
                                "window_accuracy": round(acc, 4)})
    return signals


# ------------------------------------------------- --update-weaknesses (item 404) --

SEVERITIES = ("HIGH", "MEDIUM", "LOW")
ADD_REQUIRED = ("type", "description", "evidence", "severity")


class UpdateRefused(Exception):
    """A refused update: `code` is the exit code, nothing has been written."""

    def __init__(self, code, why):
        super().__init__(why)
        self.code = code


def report_weaknesses(report):
    """The report's `weaknesses` list ([] when absent or null), or None when the
    key holds something that is not a list."""
    value = report.get("weaknesses")
    if value is None:
        return []
    return value if isinstance(value, list) else None


def needs_goal_ids(weaknesses):
    """Ids of HIGH, active weaknesses whose remediation carries no goal_id."""
    ids = []
    for w in weaknesses:
        if not isinstance(w, dict) or w.get("severity") != "HIGH" or w.get("status") != "active":
            continue
        rem = w.get("remediation")
        if rem is None or (isinstance(rem, dict) and rem.get("goal_id") is None):
            ids.append(w.get("id"))
    return ids


def _birth_id(stamp, taken):
    """A new entry's id: `wk-` and its birth time. Never a running number: two boxes
    of one agent then gave their next entry the same one, the merge driver keeps
    both, and an update that names a doubled id is refused whole."""
    base = wid = "wk-" + re.sub(r"[-:]", "", stamp)
    n = 1
    while wid in taken:
        n += 1
        wid = "%s-%d" % (base, n)
    return wid


def _nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def parse_update(data):
    """(confirm, add, set_goal) from the update JSON, or UpdateRefused(2)."""
    if not isinstance(data, dict):
        raise UpdateRefused(2, "update is not a JSON object")
    unknown = sorted(set(data) - {"confirm", "add", "set_goal"})
    if unknown:
        raise UpdateRefused(2, "unknown update key(s): %s" % ", ".join(unknown))
    confirm = data.get("confirm") or []
    add = data.get("add") or []
    set_goal = data.get("set_goal") or {}
    if not isinstance(confirm, list) or not all(_nonempty_str(c) for c in confirm):
        raise UpdateRefused(2, "confirm must be a list of weakness ids")
    if not isinstance(set_goal, dict) or not all(
            _nonempty_str(k) and _nonempty_str(v) for k, v in set_goal.items()):
        raise UpdateRefused(2, "set_goal must map weakness ids to goal ids")
    if not isinstance(add, list):
        raise UpdateRefused(2, "add must be a list")
    for i, entry in enumerate(add):
        if not isinstance(entry, dict):
            raise UpdateRefused(2, "add[%d] is not an object" % i)
        extra = sorted(set(entry) - set(ADD_REQUIRED) - {"goal_id"})
        missing = [k for k in ADD_REQUIRED if k not in entry]
        if extra or missing:
            raise UpdateRefused(2, "add[%d]: missing %s, unknown %s" % (i, missing, extra))
        if not (_nonempty_str(entry["type"]) and _nonempty_str(entry["description"])):
            raise UpdateRefused(2, "add[%d]: type and description must be non-empty" % i)
        if entry["severity"] not in SEVERITIES:
            raise UpdateRefused(2, "add[%d]: severity must be one of %s" % (i, "/".join(SEVERITIES)))
        if not isinstance(entry["evidence"], dict):
            raise UpdateRefused(2, "add[%d]: evidence must be an object" % i)
        if entry.get("goal_id") is not None and not _nonempty_str(entry["goal_id"]):
            raise UpdateRefused(2, "add[%d]: goal_id must be a goal id or null" % i)
    return confirm, add, set_goal


def apply_update(weaknesses, confirm, add, set_goal, stamp):
    """Apply one update to `weaknesses` IN PLACE; return the result. Every check
    runs before the first change, so a refusal leaves the list untouched."""
    by_id, dup_ids = {}, set()
    for w in weaknesses:
        if isinstance(w, dict) and w.get("id") is not None:
            if w["id"] in by_id:
                dup_ids.add(w["id"])
            by_id[w["id"]] = w
    if len(set(confirm)) != len(confirm):
        raise UpdateRefused(1, "an id is confirmed twice in one update")
    for wid in list(confirm) + list(set_goal):
        if wid not in by_id:
            raise UpdateRefused(1, "unknown weakness id %s" % wid)
        if wid in dup_ids:
            raise UpdateRefused(1, "weakness id %s appears more than once in the report" % wid)
    for wid in confirm:
        tc = by_id[wid].get("times_confirmed")
        if tc is not None and (not isinstance(tc, int) or isinstance(tc, bool)):
            raise UpdateRefused(1, "%s times_confirmed is not an integer (%r)" % (wid, tc))
    for wid, gid in set_goal.items():
        rem = by_id[wid].get("remediation")
        if rem is not None and not isinstance(rem, dict):
            raise UpdateRefused(1, "%s remediation is not a mapping" % wid)
        held = (rem or {}).get("goal_id")
        if held is not None and held != gid:
            raise UpdateRefused(1, "%s already has goal %s" % (wid, held))

    # The same update sent twice (a lost output, a retry) must not add its entry twice.
    here = {(w.get("type"), w.get("description")): w["id"] for w in by_id.values()
            if w.get("status") == "active"}
    for i, entry in enumerate(add):
        key = (entry["type"], entry["description"])
        if key in here:
            raise UpdateRefused(1, "add[%d] is already there as %s: confirm that one" % (i, here[key]))
        here[key] = "add[%d]" % i

    for wid in confirm:
        w = by_id[wid]
        w["last_confirmed"] = stamp
        w["times_confirmed"] = (w.get("times_confirmed") or 0) + 1
    assigned = []
    for entry in add:
        wid = _birth_id(stamp, [*by_id, *assigned])
        weaknesses.append({
            "id": wid, "type": entry["type"], "description": entry["description"],
            "evidence": entry["evidence"], "severity": entry["severity"],
            "first_detected": stamp, "last_confirmed": stamp, "times_confirmed": 1,
            "status": "active",
            "remediation": {"proposed": None, "applied": None, "goal_id": entry.get("goal_id")},
        })
        assigned.append(wid)
    for wid, gid in set_goal.items():
        w = by_id[wid]
        if w.get("remediation") is None:
            w["remediation"] = {"proposed": None, "applied": None, "goal_id": gid}
        else:
            w["remediation"]["goal_id"] = gid
    return {"assigned": assigned, "confirmed": list(confirm), "goal_set": dict(set_goal)}


def run_update(args):
    """--update-weaknesses: one validated, atomic write of `weaknesses`."""
    try:
        if yaml is None:
            raise UpdateRefused(3, "PyYAML unavailable — the report cannot be read")
        try:
            text = sys.stdin.read() if args.update_weaknesses == "-" else \
                Path(args.update_weaknesses).read_text(encoding="utf-8")
            data = json.loads(text)
        except (OSError, ValueError) as ex:
            raise UpdateRefused(2, "update file unreadable (%s)" % ex)
        confirm, add, set_goal = parse_update(data)
        if args.report_path:
            report_path = Path(args.report_path)
        else:
            if not args.agent:
                raise UpdateRefused(2, "no agent binding")
            try:
                from _paths import agent_dir  # type: ignore
                report_path = Path(agent_dir(args.agent)) / "weakness-report.yaml"
            except Exception as ex:
                raise UpdateRefused(2, "agent dir unresolved (%s)" % ex)
        report = _load_report(report_path)
        if report is None:
            raise UpdateRefused(3, "weakness-report.yaml present but unparseable")
        weaknesses = report_weaknesses(report)
        if weaknesses is None:
            raise UpdateRefused(3, "weakness-report.yaml `weaknesses` is not a list")
        stamp = datetime.now().isoformat(timespec="seconds")
        result = apply_update(weaknesses, confirm, add, set_goal, stamp)
        result["written"] = False
        if confirm or add or set_goal:
            report["weaknesses"] = weaknesses
            try:
                _write_report(report_path, report)
            except Exception as ex:
                raise UpdateRefused(4, "report write failed (%s)" % ex)
            result["written"] = True
    except UpdateRefused as ex:
        print(json.dumps({"error": str(ex), "written": False}))
        return ex.code
    print(json.dumps(result))
    return 0


def main(argv=None, run=None):
    run = run or default_run
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""))
    ap.add_argument("--report-path", default=None,
                    help="override weakness-report.yaml path (tests)")
    ap.add_argument("--world-dir", default=None,
                    help="override world dir holding the stores (tests)")
    ap.add_argument("--min-delta", type=int, default=3)
    ap.add_argument("--ambient-mult", type=float, default=2.0)
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--min-sig-outcomes", type=int, default=3)
    ap.add_argument("--max-accuracy", type=float, default=0.70)
    ap.add_argument("--no-baseline-update", action="store_true",
                    help="compute only; do not advance signal_baseline or the "
                         "run counters")
    ap.add_argument("--window-days", type=int, default=14,
                    help="backpressure window over rolled_back_at")
    ap.add_argument("--event-gap-seconds", type=int, default=60,
                    help="rollback rows closer than this are one event")
    ap.add_argument("--experience-recent", type=int, default=20)
    ap.add_argument("--update-weaknesses", metavar="FILE", default=None,
                    help="write the model's confirm/add/set_goal JSON (FILE or - "
                         "for stdin) into `weaknesses`; a separate run that reads "
                         "no store and leaves every other key as it is")
    args = ap.parse_args(argv)
    if args.update_weaknesses is not None:
        return run_update(args)

    notes = []
    out = {"seeded": False, "signals": [], "n_signals": 0,
           "guardrail_signals": [], "signature_signals": [],
           "backpressure": {"status": "not_run"}, "backpressure_signals": [],
           "experience": {"status": "not_run"},
           "baseline_updated": False, "counters_updated": False, "notes": notes,
           "weaknesses": None, "needs_goal": None}

    if yaml is None:
        notes.append("PyYAML unavailable — fail-open, no signals")
        print(json.dumps(out))
        return 0

    # Resolve paths. _paths.py is the SSOT for world/agent dirs; overrides are
    # test seams (same posture as retrieval_utility_report.py --store).
    if args.world_dir:
        world = Path(args.world_dir)
    else:
        try:
            from _paths import WORLD_DIR  # type: ignore
            world = Path(WORLD_DIR)
        except Exception as ex:
            notes.append(f"world dir unresolved ({ex}) — fail-open")
            print(json.dumps(out))
            return 0
    if args.report_path:
        report_path = Path(args.report_path)
    else:
        try:
            from _paths import agent_dir  # type: ignore
            if not args.agent:
                notes.append("no agent binding — fail-open")
                print(json.dumps(out))
                return 0
            report_path = Path(agent_dir(args.agent)) / "weakness-report.yaml"
        except Exception as ex:
            notes.append(f"agent dir unresolved ({ex}) — fail-open")
            print(json.dumps(out))
            return 0

    guards = _read_jsonl(world / "guardrails.jsonl")
    sigs = _read_jsonl(world / "pattern-signatures.jsonl")
    if not guards:
        notes.append("guardrails.jsonl empty/missing")
    if not sigs:
        notes.append("pattern-signatures.jsonl empty/missing")

    report = _load_report(report_path)
    report_unparseable = report is None
    if report_unparseable:
        notes.append("weakness-report.yaml present but unparseable — signals "
                     "computed without baseline; baseline and run-counter write "
                     "SKIPPED to avoid clobbering recoverable content")
        report = {}
    else:
        # The list the model matches against: null (never []) when it cannot be read.
        out["weaknesses"] = report_weaknesses(report)
        if out["weaknesses"] is None:
            notes.append("weakness-report.yaml `weaknesses` is not a list — "
                         "printed as null; --update-weaknesses will refuse")
        else:
            out["needs_goal"] = needs_goal_ids(out["weaknesses"])
    baseline = report.get("signal_baseline") or {}
    have_baseline = bool(baseline.get("captured_at"))
    now = datetime.now()

    gate_failures = run_schema_gates(run, world)
    schema_ok = not gate_failures
    for line in gate_failures:
        notes.append(line + " — signature and guardrail signals skipped, "
                     "signal_baseline left as it was")

    # Load the guardrail counter sidecar ONCE (). Fail-open to {} =>
    # embedded reads, i.e. exactly today's behaviour.
    # Pass the resolved world dir so a --world-dir override (tests) also isolates
    # the sidecar read; without this, the sidecar read always hits the LIVE world
    # and a test fixture that sets times_active=100 in guardrails.jsonl is silently
    # overwritten by the live sidecar value ().
    try:
        from _utilization_store import load_counters as _load_counters
        _counters = _load_counters("guardrails", world_dir=world)
    except Exception:
        _counters = {}

    # THIS MAP IS WRITTEN BACK AS THE NEXT BASELINE (see
    # "guardrail_times_active" below), while compute_guardrail_signals measures
    # the delta against the PREVIOUS one. So this read and that one must draw
    # from the SAME source: converting only one of the pair would compare a
    # sidecar `now` against an embedded `base`, and every delta would be the
    # gap between two different fields rather than movement over time.
    current_guard_map = {
        g["id"]: _times_active(g, _counters)
        for g in guards if g.get("id") and g.get("status") in (None, "active")
    }
    current_sig_map = {
        s["id"]: {"total": (s.get("outcome_stats") or {}).get("total") or 0,
                  "confirmed": (s.get("outcome_stats") or {}).get("confirmed") or 0}
        for s in sigs if s.get("id") and s.get("status") in (None, "active")
    }

    if not schema_ok:
        if have_baseline:
            out["window_start"] = baseline.get("captured_at")
    elif have_baseline:
        g_sig, median_delta = compute_guardrail_signals(
            guards, baseline.get("guardrail_times_active") or {},
            args.min_delta, args.ambient_mult, args.top_k, _counters)
        out["guardrail_signals"] = g_sig
        out["guardrail_median_delta"] = median_delta
        out["signature_signals"] = compute_signature_signals(
            sigs, baseline.get("signature_outcomes") or {},
            args.min_sig_outcomes, args.max_accuracy)
        out["window_start"] = baseline.get("captured_at")
    else:
        if not report_unparseable:
            out["seeded"] = True
            notes.append("no prior baseline — seeded; windowed signals available "
                         "from the next analysis")

    data, err = read_json(run, "core/scripts/meta-backpressure.sh", "status")
    rows = data.get("rollback_history") if isinstance(data, dict) else None
    if err is None and not isinstance(rows, list):
        err = "meta-backpressure.sh status carried no rollback_history list"
    if err is None:
        out["backpressure"], out["backpressure_signals"] = compute_backpressure(
            rows, now, args.window_days, args.event_gap_seconds)
    else:
        out["backpressure"] = {"status": "unreadable", "error": err}
        notes.append(f"backpressure source unreadable ({err}) — not a zero")

    data, err = read_json(run, "core/scripts/experience-read.sh",
                          "--recent", str(args.experience_recent))
    if err is None and not isinstance(data, list):
        err = "experience-read.sh did not return a list"
    if err is None:
        out["experience"] = compute_experience([r for r in data if isinstance(r, dict)])
    else:
        out["experience"] = {"status": "unreadable", "error": err}
        notes.append(f"experience source unreadable ({err}) — not a zero")

    out["signals"] = (
        [{"source": "pattern_signature", "id": s["id"], "detail": s}
         for s in out["signature_signals"]]
        + out["backpressure_signals"]
        + out["experience"].get("signals", []))
    out["n_signals"] = len(out["signals"])

    # ONE write: run counters every time the report is written, signal_baseline
    # only when the schema gates passed (a skipped sub-phase never advances it).
    # It goes onto the file as it is NOW: the reads above take seconds, and an
    # --update-weaknesses that lands meanwhile must not be written over.
    if not args.no_baseline_update and not report_unparseable:
        report = _load_report(report_path)
        if report is None:
            report_unparseable = True
            notes.append("weakness-report.yaml became unparseable during the run — baseline "
                         "and run counters NOT advanced; signals still valid")
    if not args.no_baseline_update and not report_unparseable:
        stamp = now.isoformat(timespec="seconds")
        report["last_analyzed"] = stamp
        prev = report.get("analysis_count")
        if prev is None or (isinstance(prev, int) and not isinstance(prev, bool)):
            report["analysis_count"] = (prev or 0) + 1
        else:
            notes.append(f"analysis_count is not an integer ({prev!r}) — left as it was")
        report.setdefault("weaknesses", [])
        if schema_ok:
            report["signal_baseline"] = {
                "captured_at": stamp,
                "guardrail_times_active": current_guard_map,
                "signature_outcomes": current_sig_map,
            }
        try:
            _write_report(report_path, report)
            out["baseline_updated"] = schema_ok
            out["counters_updated"] = True
            out["analysis_count"] = report.get("analysis_count")
            out["last_analyzed"] = stamp
        except Exception as ex:
            notes.append(f"report write failed ({ex}) — baseline and run counters "
                         "NOT advanced; signals still valid")

    print(json.dumps(out, default=str))  # an unquoted YAML date in weaknesses is a date
    return 0


if __name__ == "__main__":
    sys.exit(main())
