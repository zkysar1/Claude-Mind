#!/usr/bin/env python3
"""monitor-finding-convert.py -- FW-1b finding->goal converter ( / ).

The value-preserving half of FW-1b. When a demoted monitoring probe TRIPS (run by
monitor-tick.py), this converts the trip into ONE deduped Investigate/Unblock goal
filed into the probe's target_asp, with origin_signal "<prefix>:<probe-id>" and the
trip evidence in the description. The scan leaves the goal queue; the FINDING
re-enters it -- but only when there is work, and only ONCE per open finding
(guard-441 orphan-linkage answered; rb-428 dedup discipline).

Modeled on the existing finding->goal converters this generalizes:
  - g-115-105  (loop-stall warnings -> backlog goals)
  - g-115-754 / insight-trigger-sweep.py (insight_triggers -> goals; the canonical conversion)
  - silent-gap-audit.py file_investigate() (the _rt daemon add-goal + Duplication-override pattern)

DEDUP (the idempotency mechanism): before filing, scan OPEN goals (world+agent) for
the probe's origin_signal. A probe that trips every tick until fixed files ONE open
goal, not N -- the prior cadence's goal is now an open goal carrying the origin_signal,
so this scan suppresses the re-file. (Same pattern as the rb-428 sweep family.)

Importable: convert_finding(probe, evidence, ...) is the unit-tested seam; the test
injects `goals` (a fake open-goal corpus) and `filer` (a fake daemon) to stay hermetic.
The CLI path resolves both from the live daemon via _rt.

Guards: guard-614 (JSON stdout), guard-645 (field reads with defaults), guard-549
(ASCII output), guard-759 (no /tmp). FAIL-OPEN: a converter error must never abort the
monitor-tick that called it -- the CLI exits 0 and reports {"filed": false, "error": ...}.
"""
import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
try:
    import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)
except Exception:  # pragma: no cover - _rt always importable in-tree
    _rt = None

# : never hardcode the escalation aspiration —  is the UPSTREAM
# deployment's queue and does not exist elsewhere, so a literal files nothing.
try:
    from _paths import AGENT_DIR, CORE_ROOT, WORLD_DIR
    from _escalation_target import (resolve as _resolve_asp, source_flag as _asp_source,
                                    _existing_ids as _live_asp_ids)
    ESCALATION_ASP, _ESCALATION_ASP_VIA = _resolve_asp(CORE_ROOT, WORLD_DIR, AGENT_DIR)
    ESCALATION_SOURCE = _asp_source(ESCALATION_ASP, WORLD_DIR, AGENT_DIR)
except Exception:
    ESCALATION_ASP, _ESCALATION_ASP_VIA, ESCALATION_SOURCE = (
        "asp-115", "fallback:import-failed", "world")
    AGENT_DIR = CORE_ROOT = WORLD_DIR = _resolve_asp = _asp_source = _live_asp_ids = None


def origin_signal_for(probe):
    """origin_signal = '<prefix>:<probe-id>' (drives dedup + traceability)."""
    prefix = (probe.get("origin_signal_prefix") or "monitor-probe").strip()
    pid = (probe.get("id") or "unknown").strip()
    return "%s:%s" % (prefix, pid)


def _goal_text(g):
    return " ".join(str(g.get(k) or "") for k in ("title", "description", "origin_signal"))


def is_duplicate(origin_signal, probe_id, open_goals, completed_goals=None):
    """A finding is already covered when ANY open goal carries this origin_signal,
    OR its text references the probe id (handles a goal filed before the prefix
    convention, or hand-filed). Conservative: a single open match suppresses the
    re-file (the rb-428 idempotency contract).

    g-115-3048: ALSO suppress when a COMPLETED goal carries this EXACT
    origin_signal. Previously is_duplicate scanned open goals only, so a
    finding already converted+completed under this origin_signal was NOT
    deduped and re-filed a duplicate of done work (the completed-twin blind
    spot; sibling incident g-115-3046). The completed scan is EXACT
    origin_signal ONLY — the fuzzy text/pid checks stay open-goals-only to
    keep false positives low."""
    osig = (origin_signal or "").strip()
    pid = (probe_id or "").strip()
    for g in open_goals or []:
        if not isinstance(g, dict):
            continue
        if (g.get("origin_signal") or "").strip() == osig and osig:
            return True
        text = _goal_text(g)
        if osig and osig in text:
            return True
        if pid and pid in text:
            return True
    if osig:
        for g in completed_goals or []:
            if not isinstance(g, dict):
                continue
            if (g.get("origin_signal") or "").strip() == osig:
                return True
    return False


def build_record(probe, evidence):
    """Construct the goal record for a tripped probe. Defaults keep the record
    valid when the registry entry is minimal (guard-645). A derived record that
    is not a trip (monitor-tick's detector-dark finding) carries its own
    `record_description`, which replaces the trip text; no registry entry sets it."""
    pid = (probe.get("id") or "unknown").strip()
    osig = origin_signal_for(probe)
    title = (probe.get("title") or "Investigate: monitor-tick probe %s tripped" % pid).strip()
    ev = (evidence or "").strip()
    if len(ev) > 1800:
        ev = ev[:1800] + " ...[truncated]"
    desc = probe.get("record_description") or (
        "Demoted monitoring probe '%s' TRIPPED (FW-1b monitor-tick, g-317-13).\n\n"
        "Probe script: %s\n"
        "on_trip: %s\n"
        "Trip evidence (probe stdout/stderr):\n%s\n\n"
        "This goal is the value-preserving reaction to a probe that no longer "
        "occupies a selection slot while clean. Investigate the tripped condition; "
        "when resolved, the probe returns clean and files nothing further. "
        "Dedup origin_signal: %s." % (
            pid, probe.get("script") or "(unset)", probe.get("on_trip") or "file_goal",
            ev or "(no output captured)", osig)
    )
    return {
        "title": title[:140],
        "description": desc,
        "priority": (probe.get("priority") or "MEDIUM").strip().upper(),
        "participants": ["agent"],
        "category": (probe.get("category") or "framework-architecture").strip(),
        "intended_agent": "either",
        "origin_signal": osig,
        "tags": ["monitor-tick", "fw-1b", pid],
    }


def _read_open_goals(source):
    if _rt is None:
        return []
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except Exception as e:  # _rt.RtError or transport error
        print("[monitor-finding-convert] WARN: read %s goals failed: %s" % (source, e),
              file=sys.stderr)
        return []
    try:
        data = _rt.tolerant_decode_aggregate("monitor-finding-convert: %s" % source, out)
    except Exception:
        return []
    goals = []
    for asp in (data or []):
        if isinstance(asp, dict):
            for g in asp.get("goals", []) or []:
                # +candidate — §11b/ (world/conventions/goal-intake-management.md).
                # HIGHEST-SEVERITY row of that sweep: this feeds is_duplicate() below, so
                # a candidate missing here makes the dedup gate a DUPLICATE GENERATOR —
                # the converter would file a fresh goal for a finding an existing
                # candidate already covers, inflating the very intake the tier reduces.
                if isinstance(g, dict) and g.get("status") in ("pending", "in-progress", "candidate"):
                    goals.append(g)
    return goals


def _read_completed_goals(source):
    """Read COMPLETED goals from active aspirations (world/agent) for the
    g-115-3048 completed-twin dedup. Mirrors _read_open_goals but filters
    status == 'completed'. Used ONLY for the EXACT origin_signal match in
    is_duplicate (the fuzzy text/pid checks stay open-goals-only). Fail-open:
    any read/decode error yields [] so the converter never aborts."""
    if _rt is None:
        return []
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except Exception as e:  # _rt.RtError or transport error
        print("[monitor-finding-convert] WARN: read %s completed goals failed: %s" % (source, e),
              file=sys.stderr)
        return []
    try:
        data = _rt.tolerant_decode_aggregate("monitor-finding-convert-completed: %s" % source, out)
    except Exception:
        return []
    goals = []
    for asp in (data or []):
        if isinstance(asp, dict):
            for g in asp.get("goals", []) or []:
                if isinstance(g, dict) and g.get("status") == "completed":
                    goals.append(g)
    return goals


def _default_filer(target_asp, record, source, origin_signal):
    """Real daemon filer: _rt add-goal with a Duplication override justified by
    THIS converter's own (stricter) origin_signal dedup having already passed."""
    if _rt is None:
        raise RuntimeError("_rt unavailable")
    override = {"Duplication": (
        "monitor-tick dedup confirmed origin_signal '%s' not carried by any open "
        "goal (world+agent active scan)" % origin_signal)}
    resp = _rt.aspirations_add_goal(target_asp, record, source=source, overrides=override)
    gid = None
    if isinstance(resp, dict):
        g = resp.get("goal")
        if isinstance(g, dict):
            gid = g.get("id")
        gid = gid or resp.get("id")
    return gid


def resolve_target(requested, source, *, core_root, world_dir, agent_dir):
    """(aspiration id, source, resolved_via) a tripped probe's goal is filed into ().

    The probe's own target_asp is kept, with the queue it was asked to file into, when
    that aspiration is LIVE there: a deployment that owns it is unchanged. A target that
    is absent, retired, archived or completed answers aspiration_not_found (or lands
    where nothing selects), so the shared escalation resolver names this world's filing
    home instead and `source_flag` the queue holding it. With nothing live to resolve to
    the resolver returns its loud fallback and the add refuses visibly: never a silent drop.
    """
    if _resolve_asp is None:
        raise RuntimeError("escalation resolver unavailable (import failed)")
    requested = (requested or "").strip()
    store = agent_dir if source == "agent" else world_dir
    if requested and store and requested in _live_asp_ids(Path(store) / "aspirations.jsonl"):
        return requested, source, "probe:target_asp"
    asp, via = _resolve_asp(core_root, world_dir, agent_dir)
    return asp, _asp_source(asp, world_dir, agent_dir), via


def convert_finding(probe, evidence, *, source="world", goals=None,
                    completed_goals=None, filer=None, dry_run=False,
                    core_root=None, world_dir=None, agent_dir=None):
    """Convert a tripped probe into ONE deduped goal. Returns a result dict.

    Injection seams (hermetic test): `goals` overrides the open-goal corpus
    (default: live daemon read of world+agent); `completed_goals` overrides
    the completed-goal corpus used for the g-115-3048 EXACT origin_signal
    dedup (default: live read, or [] when `goals` is injected so tests stay
    hermetic); `filer(target_asp, record, source, origin_signal) -> goal_id`
    overrides the daemon add-goal call; `core_root`/`world_dir`/`agent_dir`
    override the deployment the probe's target_asp is checked against (default:
    this one, via _paths). The result names the aspiration filed into
    (`target_asp`, `resolved_via`, and `rerouted_from` when the probe's own was
    not live). Fail-open: any error yields {"filed": false, "error": ...},
    never raises.
    """
    osig = origin_signal_for(probe)
    pid = (probe.get("id") or "unknown").strip()
    on_trip = (probe.get("on_trip") or "file_goal").strip()
    result = {"probe_id": pid, "origin_signal": osig, "on_trip": on_trip,
              "filed": False, "deduped": False, "goal_id": None, "error": None}

    if on_trip == "post_finding":
        # Findings-board path: dedup is recency-based at the board layer; we keep
        # the converter focused on the file_goal value-path and post a finding.
        result["error"] = "post_finding not handled by converter (post via board)"
        return result

    # Dedup against open goals (live read unless injected).
    # : also dedup against COMPLETED goals by EXACT origin_signal —
    # a finding already converted+completed under this origin_signal must not
    # re-file. Live mode reads both corpora; injected-corpus test mode
    # (goals is not None) uses only the injected completed_goals (default [])
    # so it never hits the live daemon.
    if goals is None:
        open_goals = _read_open_goals("world") + _read_open_goals("agent")
        completed = (completed_goals if completed_goals is not None
                     else _read_completed_goals("world") + _read_completed_goals("agent"))
    else:
        open_goals = goals
        completed = completed_goals or []
    if is_duplicate(osig, pid, open_goals, completed):
        result["deduped"] = True
        return result

    # : file under the probe's target_asp only while it is a live aspiration;
    # resolved AFTER the dedup so a re-tripping probe never re-reads the queues.
    requested = (probe.get("target_asp") or "").strip()
    try:
        target_asp, source, via = resolve_target(
            requested, source,
            core_root=CORE_ROOT if core_root is None else core_root,
            world_dir=WORLD_DIR if world_dir is None else world_dir,
            agent_dir=AGENT_DIR if agent_dir is None else agent_dir)
    except Exception as e:  # fail-open: an unreadable queue must not lose the escalation
        target_asp, via = requested or ESCALATION_ASP, "unchecked:%s" % e
    result["target_asp"], result["resolved_via"] = target_asp, via

    record = build_record(probe, evidence)
    if requested and target_asp != requested:
        result["rerouted_from"] = requested
        record["description"] += (
            "\n\nRouting: filed into %s (resolved via %s) because the probe's target_asp %s "
            "is not a live aspiration in this world." % (target_asp, via, requested))
    if dry_run:
        result["record"] = record
        return result

    fn = filer or _default_filer
    try:
        gid = fn(target_asp, record, source, osig)
        result["filed"] = gid is not None
        result["goal_id"] = gid
    except Exception as e:
        result["error"] = str(e)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="FW-1b finding->goal converter: a tripped monitor-tick probe "
                    "-> ONE deduped Investigate goal. (g-317-13)")
    ap.add_argument("--probe-id", required=True)
    ap.add_argument("--script", default="")
    ap.add_argument("--on-trip", default="file_goal", choices=["file_goal", "post_finding"])
    ap.add_argument("--target-asp", default=ESCALATION_ASP)
    ap.add_argument("--origin-prefix", default="monitor-probe")
    ap.add_argument("--title", default="")
    ap.add_argument("--priority", default="MEDIUM")
    ap.add_argument("--category", default="framework-architecture")
    # WORLD_AGENT_ONLY: cross-agent routes via MIND_AGENT env override ()
    ap.add_argument("--source", default=ESCALATION_SOURCE, choices=["world", "agent"])
    ap.add_argument("--evidence", default="")
    ap.add_argument("--evidence-file", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    evidence = a.evidence
    if a.evidence_file:
        try:
            evidence = Path(a.evidence_file).read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            print("[monitor-finding-convert] WARN: evidence-file unreadable: %s" % e,
                  file=sys.stderr)
    probe = {
        "id": a.probe_id, "script": a.script, "on_trip": a.on_trip,
        "target_asp": a.target_asp, "origin_signal_prefix": a.origin_prefix,
        "title": a.title or None, "priority": a.priority, "category": a.category,
    }
    result = convert_finding(probe, evidence, source=a.source, dry_run=a.dry_run)
    print(json.dumps(result))
    # FAIL-OPEN: always exit 0 -- a convert failure must never abort monitor-tick.
    raise SystemExit(0)


if __name__ == "__main__":
    main()
