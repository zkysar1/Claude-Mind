#!/usr/bin/env python3
"""cold-snapshot-tick.py — fleet-wide cadence tick for the cold snapshot
(g-115-5279; wired into iteration-close.sh productivity-check beside
agent-watchdog --tick / monitor-tick / embedding-index-freshness).

WHAT MOVED, AND WHAT DID NOT
----------------------------
This moves g-115-4317's TRIGGER, not its implementation. `cold-snapshot.sh`
and `cold_snapshot.py` are untouched: they still read local, tar, compress and
PUT to a fresh timestamped retention-immune key. Only the thing that decides
WHEN to run changed — from a weekly recurring goal (which burns a whole LLM
iteration to run one command) to this script-side tick.

The S3-side alternative — an Operator CopyObject job — was measured and
REJECTED by g-115-4318; do not re-propose it. Its two disqualifying findings,
neither of which a cadence change can fix: 26 of the 7991 archived files are
machine-local per `owncloud_sync._EXCLUDE_NAMES`/`_EXCLUDE_DIRS` and never
reach S3 at all (0.33% by count but 13.2% BY BYTES — the entire write-audit
lane), and server-side copy preserves objects uncompressed for ~5x the storage
of the 3.9x-compressed tarball this path already produces.

THE CADENCE STAMP IS SHARED, AND THAT IS THE WHOLE DESIGN PROBLEM
-----------------------------------------------------------------
A recurring GOAL is claimed once from the shared world queue, so it fires ~1x
per interval FLEET-WIDE. A naive per-box tick fires 1x per interval PER BOX —
~5x the snapshots and ~5x the storage on this fleet, which would hand back the
cost the move exists to save. Every sibling tick in that phase is deliberately
per-box (a per-box index, a per-box watchdog, a per-box probe state); this one
is the opposite, and reusing their per-agent WM-slot cadence pattern here would
be silently wrong.

So the stamp lives in the OBJECT STORE, at ONE fixed key beside the snapshots:

    <customer_prefix><env_id>/<prefix>/_last-run.json

Not in `world/`: a synced world file is a read-through cache with merge
semantics, and a cadence stamp with a stale-mirror race is the defect, not the
fix (`governed-store-write-classes.md` — a fence-only store with no reconciler
below the write). Not derived from the snapshot keys themselves: ListBucket is
DENIED to this principal, so the prefix cannot be enumerated. A single fixed
key can be read with GetObject, which is the same IAM action HeadObject already
uses successfully in `cold_snapshot.py`.

MEASURED, not assumed (bravo, `uname -r` 6.8.0-136-generic, 2026-08-09,
per guard-2085 clause 3 — a store you can write is not a store you can read
back until you read it back): against the live bucket, HEAD of the marker key
returned 404 (key free), and a positive control on the SAME prefix returned
`PUT: ok` then `GET: ok, 23 bytes` with a LastModified. Both actions work for
the backend client, which is the identity this tick runs as.

Overwriting one fixed key makes prior stamps NONCURRENT, and noncurrent
versions expire at 14 days — which is correct here and is the exact opposite of
the rule governing the snapshots themselves. The stamp is not precious; only
its CURRENT version is ever read. The archives keep unique keys precisely
because they ARE precious.

CLAIM FIRST, THEN RUN — AND WHY THE STUCK-DETECTOR IS NOT OPTIONAL
-------------------------------------------------------------------
The marker is written BEFORE the snapshot starts, so the race window between
two boxes ticking at once is one GET->PUT round trip (~100ms) instead of the
whole multi-minute run. The residual race is real and is stated rather than
claimed away: two boxes ticking inside that window both fire, producing 2
snapshots in an interval instead of 1. That is bounded and cheap; 5 was not.
S3 conditional writes (`IfMatch` on the ETag) would close it properly and are
the measured-if-needed improvement — deliberately not built on speculation.

Claiming first has one cost, and it is the one that matters: a run that dies
after the claim leaves a fresh marker, so the next tick would see "not due" and
skip an entire interval SILENTLY. A backup that stops running without saying so
is the failure this whole lane exists to prevent. Hence `status: running` plus
`_STUCK_SECONDS`: a claim still marked running past that ceiling is treated as
a dead run — it files an Investigate and re-fires.

That Investigate is not an extra: g-115-4317's own verification required
"file an Investigate on any non-ok verdict — a backup that reports success
without landing is worse than none". Retiring the goal moves the obligation
here; dropping it would have quietly deleted a safety property.

MODES
-----
  --tick (default)  decide, claim, spawn `--run` DETACHED, exit immediately.
                    Never waits: the snapshot is minutes of walk+compress+upload
                    and must not become the loop's iteration time. "Immediately"
                    holds up to TICK_DEADLINE_S: past that ceiling a stalled
                    object-store call is abandoned and the tick is skipped.
  --run             execute cold-snapshot.sh AND the transcripts DR copy, write
                    both verdicts back into the marker, file ONE deduped
                    Investigate naming whichever legs were not ok.

TWO LEGS, ONE CLAIM (g-372-24, 2026-09-16)
------------------------------------------
`--run` drives two independent pushes of irreplaceable state to the SAME pinned
AWS DR target: the local-filesystem tarball (`cold-snapshot.sh`) and the
object-store `transcripts/` prefix (`transcripts-dr-copy.sh`), which the tarball
structurally cannot reach because that prefix sits under no governed root. They
share this script's claim because the fleet-wide-once-per-interval problem is
the same problem, and it is the expensive one to solve twice. See
`_transcripts_leg` for the bounded-coupling argument and
`transcripts_dr_copy.py` for the lane's own measurement.
  --dry-run         report the decision only; claims nothing, spawns nothing.
  --check           READ-ONLY health verdict on the shared marker (g-115-6406):
                    one JSON object, exit 0 = on cadence / running / no object
                    store, 1 = not on cadence, 3 = the check itself broke.
                    Claims nothing, spawns nothing. `--file` adds the deduped
                    Investigate when the verdict is 1.

All paths fail-open: any error prints to stderr and returns 0, because this
runs inside productivity-check and must never abort loop continuation. (`--check`
is the exception: it is not run inside the close, and its exit code is its answer.)

THE PER-BOX LANE (--lane local, g-115-16885 F1)
-----------------------------------------------
Everything above is ONE claim per fleet per interval, which is right for the world, meta
and agent-store snapshot: any box can take it. It is wrong for the files the sync classes
machine-local (the per-agent changelog above all). They exist only on the box that writes
them, so a snapshot taken on whichever box won the marker misses every other box's file and,
once step 4 takes them out of git, archives frozen copies of them.

`--lane local` is the same tick with a marker PER BOX (`<prefix>/local/<box>/_last-run.json`,
beside that box's archives) that runs `cold-snapshot.sh --local-only`: the machine-local
files of the agents THIS box runs, no store listing, no transcripts leg. The fleet lane's
argv, marker, records and Investigate are unchanged. The local lane files its own
Investigate per box (`drift_detected:cold-snapshot-tick:local:<box>`), so one lane's open
goal cannot suppress the other's. A box that runs no agent records `nothing-to-archive`,
which reads ok.

Callers: iteration-close.sh runs it beside the fleet tick (the reducer's close). A worker box
has no close, so the framework tick job `cold-snapshot-local-lane` (core-tick-jobs.yaml, off
until a world turns it on: world-tick-jobs.md) runs this command there.

THE DETECTOR (g-115-6406): WHY decide() IS NOT ENOUGH
-----------------------------------------------------
decide() answers "should the tick fire now". It cannot answer "is the snapshot
being taken", because every way the snapshot goes quiet is a way THIS script goes
quiet. Three modes, read off the code rather than assumed:
  (b) a claim whose run died stays `status: running`. decide() does NOT refuse
      while it stands: past the stuck ceiling it re-fires and reports `stuck`, so
      the cost is bounded. But the interval branch is tested BEFORE the stuck one,
      so a claim older than one interval re-fires with `stuck: False` and no
      Investigate. assess() reports stuck at any age.
  (c) the tick is never invoked (the call site breaks, or no loop closes). Only an
      observer outside this script can see that: ColdSnapshotProbe in
      agent-watchdog.py polls `--check` from the watchdog tick, which is a
      different line of the same close phase as this tick.
  (d) the marker cannot be read. _read_marker re-raises every non-404 error, which
      main()'s fail-open net turns into `return 0` plus one stderr line nobody
      reads; _backend() maps any resolution error to None, which do_tick turns into
      a silent `return 0`. assess() calls both `unreadable`.
A verdict only helps if someone is told, so the Investigate is filed under the
detection lane (see ORIGIN_SIGNAL), not under a head the selector never offers.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

PROJECT_ROOT = SCRIPT_DIR.parent.parent
RUN_LOG = SCRIPT_DIR.parent / "logs" / "cold-snapshot.log"

# DAILY since 2026-09-16 (, owner-approved DR posture). It read 168.0
# "weekly -- inside the bucket's 14-day noncurrent net", and that reason died at
# the 09-14 cutover: the LIVE store is now the basement MinIO, whose lifecycle
# expires noncurrent versions at SEVEN days (minio-standup.sh
# NONCURRENT_EXPIRE_DAYS=7), not fourteen. A weekly snapshot therefore sat AT the
# edge of the undo window instead of inside it, and the worst-case loss of
# world+meta+agents was a full 7 days. Daily bounds it to 1 and puts the cadence
# back inside the net it was sized against. Cost is one ~142 MB upload per day
# (2026-09-13 run), which S3 ingress does not charge for.
DEFAULT_INTERVAL_HOURS = 24.0    # daily -- inside the basement store's 7-day noncurrent net
DEFAULT_STUCK_HOURS = 2.0        # a claim still "running" past this is a dead run
# --check only: not on cadence once the marker is this many intervals old. Measured
# 2026-10-29 from the marker's own version list: 15 consecutive daily claims, each
# landing 24.0 to 24.6 h after the previous run finished (runs took 0.16 to 0.5 h),
# so a healthy marker is never older than ~24.6 h when the next claim fires and
# 1.5x leaves ~11 h before a healthy fleet could read overdue. The derived value is
# overridable with COLD_SNAPSHOT_OVERDUE_HOURS; keep any override above the interval.
DEFAULT_OVERDUE_FACTOR = 1.5
DEFAULT_PREFIX = "cold-snapshots"

# Wall-clock ceiling for one --tick (). iteration-close.sh WAITS for
# this process, and the object-store client's connect/read/retry limits bound each
# socket operation, not the call. Measured at the backend's own Config: a connect
# that never completes costs one marker read 44 s, an endpoint that accepts and
# never answers 126 s, and one that answers a byte every 2.5 s 220 s (every recv
# lands inside the read timeout). 150 s = the 126 s plus headroom, so a stalled
# read still reaches its own fail-open path (an outer bound at or under the inner
# one turns that path into dead code); the ceiling stops a slower or a SECOND call.
TICK_DEADLINE_S = 150.0

# Escalation target for the Investigate this lane files. RESOLVED, never
# literal (): `` names the UPSTREAM deployment's framework
# queue and does not exist downstream, so a hardcoded id files into nothing
# there — silently, since the add-goal call still returns. The fallback arm
# only runs when the resolver itself cannot be imported.
try:
    from _paths import AGENT_DIR, CORE_ROOT, WORLD_DIR
    from _escalation_target import resolve as _resolve_asp, source_flag as _asp_source
    ASP_ID, _ASP_VIA = _resolve_asp(CORE_ROOT, WORLD_DIR, AGENT_DIR)
    ASP_SOURCE = _asp_source(ASP_ID, WORLD_DIR, AGENT_DIR)
except Exception:
    AGENT_DIR = WORLD_DIR = None
    ASP_ID, _ASP_VIA, ASP_SOURCE = "asp-115", "fallback:import-failed", "world"

# The head must be one the candidate tier EXEMPTS. An `investigate:` head is filed as
# `candidate`, which the selector never offers (core/config/aspirations.yaml
# candidate_tier: candidate_origins has investigate, exempt_origins has
# drift_detected; measured 2026-10-29, 275 investigate-head goals sit at status
# candidate; StoreOvercapProbe in agent-watchdog.py records the same first-filing
# landing). This lane exists to be acted on, so it files under the detection lane.
# Until  it read `investigate:cold-snapshot-tick`.
ORIGIN_SIGNAL = "drift_detected:cold-snapshot-tick"
DEDUP_HOURS = 48


def _hours_env(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name) or default)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _now_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _backend_with_reason():
    """(backend, why_none): the own-cloud backend, or None and the reason.

    why_none is None for the one deliberate no-store answer, LocalBackend (tests,
    local-only deployments): there is no remote retention clock to protect
    against, which is the same call `cold_snapshot.py` makes with its
    `skipped-local-backend` verdict. A string means resolution FAILED. The tick
    treats both as a silent skip; --check must not, because a store that cannot be
    resolved is not a store with nothing to protect (g-115-6406).
    """
    try:
        from storage_backend import get_backend
        b = get_backend()
        has_store = hasattr(b, "s3")
    except Exception as exc:
        return None, f"storage backend unresolvable ({type(exc).__name__})"
    if not has_store:
        return None, None
    try:
        # The marker lives WITH the archive (): when cold_snapshot.py
        # resolves a dedicated DR target, the cadence lease goes there too. A
        # `live` target shares the live backend as before. A REFUSED target
        # deliberately keeps the live backend for the marker alone, so the
        # cadence still fires and the run itself refuses loudly — returning
        # None here would skip the tick silently, which is the failure mode
        # the refusal exists to make audible.
        import cold_snapshot as cs
        target = cs.resolve_cold_target(os.environ)
        if target["mode"] == "pinned":
            return cs.build_cold_backend(target), None
        return b, None
    except Exception as exc:
        return None, f"cold-snapshot target unresolvable ({type(exc).__name__})"


def _backend():
    """The own-cloud backend, or None when there is no object store."""
    return _backend_with_reason()[0]


def _marker_key(backend, prefix: str, lane: str = "fleet") -> str:
    """The cadence marker's key. The fleet lane has ONE, beside the snapshots. The local
    lane (machine-local agent files, g-115-16885 F1) has one PER BOX, beside that box's own
    archives, because the files it protects exist only on that box."""
    base = f"{backend._customer_prefix()}{backend.env_id}/{prefix}"
    if lane == "local":
        import cold_snapshot as cs
        return f"{base}/{cs.LOCAL_LANE_DIR}/{cs.box_name()}/_last-run.json"
    return f"{base}/_last-run.json"


def _read_marker(backend, key: str):
    """(age_seconds, body_dict) for the marker, or (None, None) when absent.

    GetObject rather than HeadObject: it costs the same IAM action and one
    round trip, and it returns both LastModified and the body — and the body's
    `status` is what the stuck-detector reads.
    """
    try:
        from botocore.exceptions import ClientError
    except Exception:
        return None, None
    try:
        obj = backend.s3.get_object(Bucket=backend.bucket, Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchKey", "NotFound"):
            return None, None
        raise
    lm = obj.get("LastModified")
    age = (_now_utc() - lm).total_seconds() if lm is not None else None
    try:
        # : one transport seam for every raw reader (a plain object
        # passes through unchanged; a gzip one decodes).
        from _owncloud_codec import decode_response
        body = json.loads(decode_response(obj, key=key).decode("utf-8"))
    except Exception:
        body = {}          # unreadable body is not a reason to skip the cadence
    return age, (body if isinstance(body, dict) else {})


def _write_marker(backend, key: str, payload: dict) -> None:
    backend.s3.put_object(
        Bucket=backend.bucket, Key=key,
        Body=json.dumps(payload, indent=2).encode("utf-8"),
    )


def _lane(args) -> str:
    """`local` for the per-box lane, else `fleet`. A caller that never set the flag is fleet."""
    return "local" if getattr(args, "lane", "fleet") == "local" else "fleet"


def _lane_fields(lane: str) -> dict:
    """What a local-lane record adds to a fleet-lane one. Nothing for the fleet lane, so
    its markers, claims and printed lines stay byte-identical."""
    if lane != "local":
        return {}
    import cold_snapshot as cs
    return {"lane": "local", "box": cs.box_name()}


def _investigate_kwargs(lane: str) -> dict:
    """The extra _file_investigate arguments of the local lane (none for the fleet lane)."""
    if lane != "local":
        return {}
    return {"signal": f"{ORIGIN_SIGNAL}:local:{_lane_fields(lane)['box']}", "lane": "local"}


def decide(age_seconds, body, interval_seconds: float, stuck_seconds: float) -> dict:
    """Pure cadence decision — the unit-testable core.

    Returns {"due": bool, "reason": str, "stuck": bool}. `stuck` is reported
    separately from `due` because a dead run needs BOTH a re-fire and an
    Investigate, and the caller acts on each independently.
    """
    if age_seconds is None:
        return {"due": True, "reason": "no-marker", "stuck": False}
    if age_seconds >= interval_seconds:
        return {"due": True, "reason": f"interval-elapsed:{age_seconds / 3600:.1f}h",
                "stuck": False}
    if (body or {}).get("status") == "running" and age_seconds >= stuck_seconds:
        return {"due": True, "reason": f"prior-run-stuck:{age_seconds / 3600:.1f}h",
                "stuck": True}
    return {"due": False, "reason": f"fresh:{age_seconds / 3600:.1f}h", "stuck": False}


# --check verdicts. The first two are healthy; every other state is a finding, and
# _STATE_PHRASE is the noun phrase its Investigate title reads "reported <phrase>".
_STATE_PHRASE = {
    "stuck-running": "a stuck claim",
    "last-run-failed": "a failed last run",
    "overdue": "an overdue snapshot",
    "no-marker": "no cadence marker",
    "unreadable": "an unreadable cadence marker",
}


def assess(age_seconds, body, interval_seconds: float, stuck_seconds: float,
           overdue_seconds=None, read_error=None) -> dict:
    """Pure health verdict on the marker -- the detector's unit-testable core.

    decide() asks "should the tick fire now"; this asks "is the snapshot being
    taken", so it stays answerable when the tick is the thing that is broken (see
    THE DETECTOR in the module docstring). Returns {"state", "healthy", "detail"};
    state is one of on-cadence and running (healthy), stuck-running,
    last-run-failed, overdue, no-marker, unreadable.

    THE ORDER IS THE POINT. A read error, or a body with no recognisable status, is
    `unreadable` BEFORE any age test: _read_marker maps an undecodable body to {},
    which decide() reads as a plain age, so a corrupt marker with a fresh
    LastModified would otherwise pass as healthy. A running claim is judged against
    the stuck ceiling at ANY age; decide() stops looking once the interval passed.
    """
    if overdue_seconds is None:
        overdue_seconds = interval_seconds * DEFAULT_OVERDUE_FACTOR
    if read_error:
        return {"state": "unreadable", "healthy": False,
                "detail": f"the marker could not be read: {read_error}"}
    if age_seconds is None:
        return {"state": "no-marker", "healthy": False,
                "detail": "no cadence marker exists, so no run has ever claimed an interval"}
    hours = age_seconds / 3600
    status = (body or {}).get("status")
    if status not in ("running", "ok", "failed"):
        return {"state": "unreadable", "healthy": False,
                "detail": f"the marker was written {hours:.1f}h ago but its body has no "
                          f"recognisable status (status={status!r})"}
    if status == "running":
        if age_seconds >= stuck_seconds:
            return {"state": "stuck-running", "healthy": False,
                    "detail": f"the last claim has read status=running for {hours:.1f}h "
                              f"(stuck ceiling {stuck_seconds / 3600:.1f}h), so that run died or hung"}
        return {"state": "running", "healthy": True,
                "detail": f"a run claimed the interval {hours:.1f}h ago, inside the stuck ceiling"}
    if status == "failed":
        return {"state": "last-run-failed", "healthy": False,
                "detail": f"the marker was written {hours:.1f}h ago with status=failed "
                          f"(verdict={(body or {}).get('verdict')!r})"}
    if age_seconds >= overdue_seconds:
        return {"state": "overdue", "healthy": False,
                "detail": f"the marker was last written {hours:.1f}h ago with status=ok; the "
                          f"interval is {interval_seconds / 3600:.0f}h and overdue starts at "
                          f"{overdue_seconds / 3600:.0f}h, so no run has claimed an interval since"}
    return {"state": "on-cadence", "healthy": True,
            "detail": f"the marker was last written {hours:.1f}h ago with status=ok"}


def _describe_read_error(exc) -> str:
    """The error CLASS and provider code only, never the message: a provider
    message can carry request ids and account identifiers, and this text lands in
    a goal description."""
    try:
        code = exc.response.get("Error", {}).get("Code", "") or ""
    except Exception:
        code = ""
    return type(exc).__name__ + (f":{code}" if code else "")


def _recent_investigate_exists(signal: str = ORIGIN_SIGNAL) -> bool:
    """Suppress a duplicate tick Investigate (one per `signal`).

    Fails CLOSED (returns True) whenever the queues could not actually be READ,
    per guard-487: a swallowed error mapping to "no duplicate found" would
    re-enable exactly the unattended spam this gate exists to stop. A
    genuinely-recurring failure re-alerts after the cooldown, so erring toward
    suppression loses no durable signal.

    "Could not be read" DELIBERATELY INCLUDES an absent file, and that is the
    half a plain try/except misses. A missing path raises nothing — it just
    skips — so an exception-only net leaves the no-file case failing OPEN while
    the docstring says CLOSED. Under own-cloud the local tree is a read-through
    cache (guard-980), so "not present on this box" is an ordinary state rather
    than a filesystem fault: the miss is reachable, not exotic. Hence
    `read_any`, which distinguishes "read the queues and found nothing" from
    "never read a queue at all" — two states a bare `return False` renders
    identically. (Found by the g-115-5279 fresh-eyes pass on this file, with
    both queues pointed at nonexistent paths: the gate returned False.)
    """
    cutoff = _dt.datetime.now() - _dt.timedelta(hours=DEDUP_HOURS)
    if WORLD_DIR is None and AGENT_DIR is None:
        return True          # queues unresolvable — suppress rather than spam
    paths = [Path(p) / "aspirations.jsonl" for p in (WORLD_DIR, AGENT_DIR) if p]
    read_any = False
    for path in paths:
        try:
            if not path.exists():
                continue
            read_any = True
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        asp = json.loads(line)
                    except json.JSONDecodeError:
                        continue    # one bad line is not a gate-disabling error
                    for g in asp.get("goals", []):
                        if (g.get("origin_signal") or "") != signal:
                            continue
                        if g.get("status") in ("pending", "in-progress"):
                            return True
                        created = (g.get("created_at") or g.get("created_date")
                                   or g.get("created"))
                        if not created:
                            return True
                        try:
                            if _dt.datetime.fromisoformat(str(created)) > cutoff:
                                return True
                        except (ValueError, TypeError):
                            continue
        except Exception:
            return True
    return False if read_any else True


def _file_investigate(reason: str, detail: str, headline: str = "",
                      signal: str = ORIGIN_SIGNAL, lane: str = "fleet") -> dict:
    """File a deduped Investigate under  via aspirations-add-goal.sh.

    `headline` replaces the opening sentence for a caller that did not fire the
    snapshot (the --check detector); the default describes a run that did. The per-box
    lane (g-115-16885 F1) files under its own `signal` and names its box, so one lane's
    open goal never suppresses the other's.
    """
    if (_recent_investigate_exists() if signal == ORIGIN_SIGNAL
            else _recent_investigate_exists(signal)):
        return {"filed": False, "suppressed": "recent-duplicate"}
    filer = os.environ.get("MIND_AGENT") or "<see description>"
    opening = headline or (f"cold-snapshot-tick.py ({filer}) fired the cold snapshot "
                           f"and the run did not report verdict=ok.")
    payload = {
        "title": f"Investigate: cold-snapshot tick reported {reason} — the scheduled "
                 f"retention-immune backup may not have landed",
        "description": (
            f"{opening} Detail: {detail}\n\n"
            f"This lane replaced recurring goal g-115-4317, whose verification "
            f"required an Investigate on any non-ok verdict — a backup that "
            f"reports success without landing is worse than none.\n\n"
            f"Triage: (1) read core/logs/cold-snapshot.log for the run output; "
            f"(2) re-run `bash core/scripts/cold-snapshot.sh --output json` by "
            f"hand and read the verdict field; (3) the cadence marker is the S3 "
            f"object <env>/cold-snapshots/_last-run.json — its `status` and "
            f"`verdict` record what the last run believed; (4) a marker stuck at "
            f"status=running means the run process died after claiming, so look "
            f"for a crash rather than an upload failure. ListBucket is DENIED to "
            f"this principal, so verify by head/get on a known key, never by "
            f"listing the prefix; (5) this goal is a snapshot taken when it was "
            f"filed, so re-read the marker first with `py -3 "
            f"core/scripts/cold-snapshot-tick.py --check` (read-only; exit 0 is "
            f"healthy, 1 is not on cadence) before acting on it."
        ),
        "priority": "MEDIUM",
        "participants": ["agent"],
        "category": "infrastructure",
        "origin_signal": signal,
        "work_class": "framework",
        "intended_agent": "either",
        "tags": ["cold-snapshot", "backup-integrity", "cold-snapshot-tick"],
        # Without outcomes the goal can only be asserted done (the verification-
        # outcomes advisory). The duplication gate scores a file path found in an
        # OUTCOME as a target file and blocks against every open goal that touches
        # it, and this filer is unattended: a dry run on wording that carried this
        # script's path blocked on an unrelated open goal (2026-10-29). So the
        # second outcome names the mode and the command sits in triage step (5).
        "verification": {"outcomes": [
            "the closure note names the cause of the state this goal reports, read "
            "from core/logs/cold-snapshot.log and the marker rather than inferred",
            "the tick's read-only `--check` mode (triage step 5 in the description) "
            "exits 0 after a scheduled run has landed since the fix",
        ]},
    }
    if lane == "local":
        import cold_snapshot as cs
        box = cs.box_name()
        payload["title"] = payload["title"].replace(
            "cold-snapshot tick", f"cold-snapshot tick (machine-local lane, box {box})", 1)
        payload["description"] += (
            f"\n\nLANE: this is the per-box lane for machine-local agent files "
            f"(g-115-16885 F1), box {box}. It differs from the triage above in four "
            f"ways: re-run with `bash core/scripts/cold-snapshot.sh --local-only --output "
            f"json`; the marker is <env>/cold-snapshots/local/{box}/_last-run.json; read it "
            f"with `py -3 core/scripts/cold-snapshot-tick.py --check --lane local`; and no "
            f"transcripts leg runs in this lane.")
    try:
        from _runtime_bash import bash_cmd     # Windows-safe bash resolution (guard-580)
        script_path = (SCRIPT_DIR / "aspirations-add-goal.sh").as_posix()
        result = subprocess.run(
            bash_cmd(script_path, "--source", ASP_SOURCE, ASP_ID),
            input=json.dumps(payload), capture_output=True, text=True, timeout=30,
        )
    except Exception as exc:
        return {"filed": False, "error": str(exc)[:200]}
    if result.returncode != 0:
        return {"filed": False, "rc": result.returncode,
                "stderr": (result.stderr or "").strip()[:300]}
    return {"filed": True}


def _tick_with_deadline(args, deadline_s: float) -> int:
    """do_tick under one wall-clock ceiling, so the close that waits on it cannot be stretched.

    A worker thread and a join, not SIGALRM, so it holds on every platform this
    runs on (agent-watchdog's _check_with_deadline is the precedent). The thread
    is a daemon: an abandoned call ends with this short-lived process instead of
    holding it open. A ceiling that lands after the claim write but before the
    detached run spawned leaves a claim with no run, which the stuck-detector
    re-fires after DEFAULT_STUCK_HOURS, as it does for any run that dies after
    its claim. do_tick's exception is re-raised HERE so main()'s fail-open
    handler still sees it.
    """
    box: dict = {}

    def _worker():
        try:
            box["rc"] = do_tick(args)
        except BaseException as exc:       # handed back below, never lost on the thread
            box["exc"] = exc

    worker = threading.Thread(target=_worker, name="cold-snapshot-tick", daemon=True)
    worker.start()
    worker.join(deadline_s)
    if worker.is_alive():
        print(f"[cold-snapshot-tick] tick exceeded its {deadline_s:g}s wall-clock bound - "
              f"skipped this tick (fail-open; the stalled call is abandoned and ends with "
              f"this process)", file=sys.stderr)
        return 0
    if "exc" in box:
        raise box["exc"]
    return box["rc"]


def do_tick(args) -> int:
    backend = _backend()
    if backend is None:
        return 0                      # LocalBackend / no store — nothing to protect
    lane = _lane(args)
    key = _marker_key(backend, args.prefix, lane)
    interval = _hours_env("COLD_SNAPSHOT_INTERVAL_HOURS", DEFAULT_INTERVAL_HOURS) * 3600
    stuck = _hours_env("COLD_SNAPSHOT_STUCK_HOURS", DEFAULT_STUCK_HOURS) * 3600

    age, body = _read_marker(backend, key)
    verdict = decide(age, body, interval, stuck)

    if args.dry_run:
        print(json.dumps({"op": "cold-snapshot-tick", "marker_key": key,
                          "dry_run": True, **verdict, **_lane_fields(lane)}))
        return 0
    if not verdict["due"]:
        return 0                      # quiet on the common case (every iteration)

    if verdict["stuck"]:
        _file_investigate(
            "a stuck claim",
            f"the previous claim was still marked status=running after "
            f"{(age or 0) / 3600:.1f}h, so that run died before recording a verdict",
            **_investigate_kwargs(lane),
        )

    # CLAIM before running — this write is what makes every other box's next
    # tick read "fresh" and stand down.
    _write_marker(backend, key, {
        "status": "running",
        "claimed_at": _now_utc().isoformat(timespec="seconds"),
        "claimed_by_agent": os.environ.get("MIND_AGENT") or "unknown",
        "claimed_by_env": backend.env_id,
        "reason": verdict["reason"],
        **_lane_fields(lane),
    })

    RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
    log_f = open(RUN_LOG, "ab")
    kwargs = {"stdout": log_f, "stderr": log_f, "cwd": str(PROJECT_ROOT)}
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP — survives the parent bash
        # exiting (nohup/disown are flaky on Git Bash).
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(
        [sys.executable, str(SCRIPT_DIR / "cold-snapshot-tick.py"),
         "--run", "--prefix", args.prefix,
         *(["--lane", "local"] if lane == "local" else [])], **kwargs)
    print(json.dumps({"op": "cold-snapshot-tick", "spawned": True,
                      "marker_key": key, **verdict, **_lane_fields(lane)}))
    return 0


def do_check(args) -> int:
    """Read-only health verdict on the shared marker: one JSON object on stdout,
    exit 0 healthy / no object store, 1 not on cadence, 3 the check itself broke.

    Claims nothing and spawns nothing, so it is safe to run by hand and from a
    probe. With --file an unhealthy verdict also files the deduped Investigate; the
    watchdog probe passes it only on its confirming poll, and a by-hand run never
    does. The marker key is not printed: it carries the customer prefix.
    """
    try:
        interval_h = _hours_env("COLD_SNAPSHOT_INTERVAL_HOURS", DEFAULT_INTERVAL_HOURS)
        stuck_h = _hours_env("COLD_SNAPSHOT_STUCK_HOURS", DEFAULT_STUCK_HOURS)
        overdue_h = _hours_env("COLD_SNAPSHOT_OVERDUE_HOURS",
                               interval_h * DEFAULT_OVERDUE_FACTOR)
        lane = _lane(args)
        backend, why = _backend_with_reason()
        age = body = read_error = None
        if backend is None and why is None:
            verdict = {"state": "not-applicable", "healthy": True,
                       "detail": "no object store on this backend, so no remote "
                                 "retention clock to protect"}
        else:
            if backend is None:
                read_error = why
            else:
                try:
                    age, body = _read_marker(backend, _marker_key(backend, args.prefix, lane))
                except Exception as exc:
                    read_error = _describe_read_error(exc)
            verdict = assess(age, body, interval_h * 3600, stuck_h * 3600,
                             overdue_h * 3600, read_error)
        out = {"op": "cold-snapshot-check", **verdict,
               "age_hours": None if age is None else round(age / 3600, 2),
               "interval_hours": interval_h, "stuck_hours": stuck_h,
               "overdue_hours": overdue_h,
               "marker_status": (body or {}).get("status"),
               "marker_verdict": (body or {}).get("verdict"),
               "finished_at": (body or {}).get("finished_at"),
               "claimed_by_agent": (body or {}).get("claimed_by_agent"),
               **_lane_fields(lane)}
        if args.file and not verdict["healthy"]:
            filer = os.environ.get("MIND_AGENT") or "unknown"
            out["filed"] = _file_investigate(
                _STATE_PHRASE[verdict["state"]], verdict["detail"],
                headline=(f"cold-snapshot-tick.py --check ({filer}) read the "
                          f"{'per-box' if lane == 'local' else 'shared'} "
                          f"cadence marker and the cold snapshot is not on cadence "
                          f"({verdict['state']})."),
                **_investigate_kwargs(lane))
        print(json.dumps(out))
        return 0 if verdict["healthy"] else 1
    except Exception as exc:
        print(f"[cold-snapshot-tick --check] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3


def _error_classes(errors) -> list:
    """Collapse the copier's first per-object error rows to `phase:ExceptionType`
    strings, preserving order, without the object key or the error message.

    The copier's error rows (owncloud-store-enumerate.py) carry `key`, `phase`
    and `error` ("<ExceptionType>: <message>"). The marker and the filed
    Investigate are readable fleet-wide, so a key and a message must not go
    there; phase plus exception class is enough to tell a transient store
    error from a source object that changed while it was read (g-115-15477).
    A row that is not a dict is kept as its truncated repr, so an unexpected
    shape never drops out silently.
    """
    classes = []
    for row in (errors or [])[:3]:
        if isinstance(row, dict):
            cls = (str(row.get("error") or "").split(":", 1)[0].strip()
                   or "Unknown")
            classes.append(f"{row.get('phase') or 'unknown'}:{cls}")
        else:
            classes.append(str(row)[:120])
    return classes


def _transcripts_leg() -> dict:
    """Copy the `transcripts/` prefix to the pinned DR target, as a SECOND leg
    of this one daily claim.

    WHY IT RIDES HERE rather than on a tick of its own. Both legs push
    irreplaceable state to the same pinned AWS target on the same cadence, and
    the hard part of a shared-store cadence is the fleet-wide claim this script
    already solves (see THE CADENCE STAMP IS SHARED above): a per-box tick would
    fire ~11x per interval. A second tick would need a second marker, a second
    stuck-detector and a second call site to re-derive all of it.

    The coupling is one-directional and bounded: this runs AFTER the snapshot's
    own verdict is computed, every failure is caught here, and nothing it returns
    can change `ok`. A transcripts failure is reported in the marker and in the
    combined Investigate — it can never mark the snapshot failed, and it can
    never abort the run.

    `transcripts_dr_copy.py` carries the rationale for the lane itself.
    """
    try:
        from _runtime_bash import bash_cmd
        proc = subprocess.run(
            bash_cmd((SCRIPT_DIR / "transcripts-dr-copy.sh").as_posix(),
                     "--output", "json"),
            capture_output=True, text=True, timeout=3600, cwd=str(PROJECT_ROOT),
        )
        try:
            out = json.loads((proc.stdout or "").strip() or "{}")
        except json.JSONDecodeError:
            out = {}
        verdict = out.get("verdict") or ("error" if proc.returncode else "unknown")
        detail = (proc.stderr or "").strip()[-500:] or f"rc={proc.returncode}"
        # : the copier's own stderr and errors ride in the JSON on
        # STDOUT; the wrapper's stderr alone is just the [target] lines, so a
        # verdict=error read as an empty cause. Keep both.
        # : the rows are collapsed to phase:class — this detail rides
        # into the filed Investigate, which is readable fleet-wide, so no object
        # key and no message goes there — and the copier's failed count rides
        # alongside so a partial failure is visible without opening the copier's
        # report. failed=0 writes nothing (the marker stays as it was).
        failed = out.get("failed")
        parts = []
        if failed:
            parts.append(f"failed={failed}")
        inner = ((out.get("detail") or "").strip()
                 + " " + "; ".join(_error_classes(out.get("errors")))).strip()
        if inner:
            parts.append(inner)
        if parts:
            detail = (detail + " | copier: " + " ".join(parts))[-900:]
    except Exception as exc:
        out, verdict = {}, "error"
        detail = str(exc)[:500]
        failed = None
    # The two skip verdicts are correct no-ops (not own-cloud; the live store IS
    # the DR target), exactly as `skipped-local-backend` is for the snapshot.
    ok = verdict in ("ok", "skipped-local-backend", "skipped-live-is-dr")
    return {"verdict": verdict, "ok": ok, "detail": detail,
            "copied": out.get("copied"), "copied_gib": out.get("copied_gib"),
            "failed": failed}


# ---------------------------------------------------------------------------
# KEEP THE NEWEST N AND THE FIRST OF EACH MONTH (owner, 2026-12-12, )
# ---------------------------------------------------------------------------
# "If we are backing up everyday day, and keeping more than three days of those
# backups, then we are keeping way too much." Later the same day: "what if we kept
# monthly copies of backups? ... one copy per month forever", with a one-time
# backfill for the months already stored. After a run whose archive landed and
# verified (verdict ok), every older snapshot of THIS lane is deleted except the
# newest COLD_SNAPSHOT_KEEP (default 3) and the first snapshot to land in each
# calendar month (the stamp's YYYY-MM), which is never deleted. The first run after
# this landed applied the rule to every snapshot already stored: that was the
# backfill. Snapshots are ordered by the store's own LastModified, so stamps written
# by boxes on different local clocks still sort right.
# A run that did not verify never prunes, so a broken job keeps the last good copies
# rather than deleting them; a snapshot newer than this run's (another box ran since)
# makes the prune refuse. Only snapshots that are backups count toward the newest N
# and the month's first: a stamp with verified.json, or with neither marker (written
# before the markers existed). A stamp with started.json and no verified.json is a
# run that never verified; it is held while fewer than N good stamps are newer, then
# deleted. One exception: a calendar month with no good stamp keeps, for good, its
# newest stamp that landed with a warning (degraded.json: the archive's size verified
# but the verdict was degraded), so a month whose every run warned still keeps a copy.
# Only the files a snapshot writes (its archive, receipt.json and the three markers)
# are deleted; anything else under an old stamp is reported and left.
# The deletes leave delete markers (the pinned principal may not delete versions,
# measured 2026-12-12) and the bucket's noncurrent expiry removes the bytes. Listing
# was measured ALLOWED for the pinned principal on 2026-12-12; a failed listing skips
# the prune and says so in the marker.
DEFAULT_KEEP = 3
_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}$")


def _keep_count() -> int:
    raw = os.environ.get("COLD_SNAPSHOT_KEEP", "").strip()
    try:
        return int(raw) if raw else DEFAULT_KEEP
    except ValueError:
        return DEFAULT_KEEP


def prune_old_snapshots(backend, prefix: str, lane: str, new_archive_key, keep: int) -> dict:
    """Delete this lane's snapshots older than the newest `keep`. Never raises on a
    store error: the result says what was kept, pruned, left and why it skipped."""
    import cold_snapshot as cs
    out = {"keep": keep, "kept": [], "monthly": {}, "pruned": [], "deleted_keys": 0,
           "left": [], "unverified": [], "monthly_from_warning": [], "skipped": None}
    if keep < 1:
        out["skipped"] = "disabled (COLD_SNAPSHOT_KEEP below 1)"
        return out
    base = f"{backend._customer_prefix()}{backend.env_id}/{prefix}/"
    if lane == "local":
        base += f"{cs.LOCAL_LANE_DIR}/{cs.box_name()}/"
    new_stamp = None
    if new_archive_key and new_archive_key.startswith(base):
        new_stamp = new_archive_key[len(base):].split("/", 1)[0]
    if not new_stamp or not _STAMP_RE.match(new_stamp):
        out["skipped"] = "the new archive key is not a stamp under this lane"
        return out
    snaps = {}
    try:
        pages = backend.s3.get_paginator("list_objects_v2").paginate(
            Bucket=backend.bucket, Prefix=base)
        for page in pages:
            for obj in page.get("Contents", []):
                stamp, _, name = obj["Key"][len(base):].partition("/")
                if not name or "/" in name or not _STAMP_RE.match(stamp):
                    continue
                snap = snaps.setdefault(stamp, {"keys": [], "newest": None})
                snap["keys"].append((obj["Key"], name))
                if snap["newest"] is None or obj["LastModified"] > snap["newest"]:
                    snap["newest"] = obj["LastModified"]
    except Exception as exc:
        out["skipped"] = f"listing failed ({type(exc).__name__}); nothing pruned"
        return out
    if new_stamp not in snaps:
        out["skipped"] = "the new snapshot is not listed; nothing pruned"
        return out
    order = sorted(snaps, key=lambda s: (snaps[s]["newest"], s))
    if order[-1] != new_stamp:
        out["skipped"] = f"a snapshot newer than this run's exists ({order[-1]}); nothing pruned"
        return out
    # A run that wrote started.json but never verified.json failed or died: it is not a
    # backup, so it neither counts toward the newest `keep` nor stands for its month. A
    # stamp with neither marker predates them and counts as good, as it always did.
    names = {s: {n for _, n in snaps[s]["keys"]} for s in order}
    good = [s for s in order
            if cs.VERIFIED_MARKER in names[s] or cs.STARTED_MARKER not in names[s]]
    out["unverified"] = [s for s in order if s not in set(good)]
    out["kept"] = good[-keep:]
    for stamp in good:                      # the first good one in its month, for good
        out["monthly"].setdefault(stamp[:7], stamp)
    # A month with no good stamp keeps its newest warning stamp (landed whole, verdict
    # degraded) for good: a copy with a warning beats no copy of that month at all.
    clean_months = set(out["monthly"])
    for stamp in out["unverified"]:         # oldest first, so the newest wins
        if cs.DEGRADED_MARKER in names[stamp] and stamp[:7] not in clean_months:
            out["monthly"][stamp[:7]] = stamp
    out["monthly_from_warning"] = sorted(set(out["monthly"]) - clean_months)
    keepers = set(out["kept"]) | set(out["monthly"].values())
    # a failed run waits until `keep` good runs have landed after it, so a reader can
    # still see what went wrong while the newest backups are failing
    held = {s for s in out["unverified"]
            if sum(1 for g in good if order.index(g) > order.index(s)) < keep}
    expected = {"receipt.json", "world-meta.tar.gz", cs.LOCAL_ARCHIVE_NAME,
                cs.STARTED_MARKER, cs.VERIFIED_MARKER, cs.DEGRADED_MARKER}
    for stamp in order:
        if stamp in keepers or stamp in held:
            continue
        for key, name in snaps[stamp]["keys"]:
            if name not in expected:
                out["left"].append(key[len(base):])
                continue
            try:
                backend.s3.delete_object(Bucket=backend.bucket, Key=key)
                out["deleted_keys"] += 1
            except Exception as exc:
                out["left"].append(f"{key[len(base):]} ({type(exc).__name__})")
        out["pruned"].append(stamp)
    return out


def do_run(args) -> int:
    """Execute the snapshot AND the transcripts DR copy, recording both verdicts
    in the shared marker."""
    from _runtime_bash import bash_cmd
    lane = _lane(args)
    script_path = (SCRIPT_DIR / "cold-snapshot.sh").as_posix()
    started = _now_utc().isoformat(timespec="seconds")
    result_json, verdict, detail = {}, "error", ""
    try:
        proc = subprocess.run(
            bash_cmd(script_path, *(["--local-only"] if lane == "local" else []),
                     "--output", "json"),
            capture_output=True, text=True, timeout=3600, cwd=str(PROJECT_ROOT),
        )
        try:
            result_json = json.loads((proc.stdout or "").strip() or "{}")
        except json.JSONDecodeError:
            result_json = {}
        verdict = result_json.get("verdict") or ("error" if proc.returncode else "unknown")
        detail = (proc.stderr or "").strip()[-500:] or f"rc={proc.returncode}"
    except subprocess.TimeoutExpired as exc:
        # The child's stderr up to the kill carries its phase lines; the bare
        # exception text drops them. It is bytes here even under text=True.
        partial = exc.stderr or ""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        detail = f"timed out after {exc.timeout:g}s | stderr: {partial.strip()[-400:]}"
    except Exception as exc:
        detail = str(exc)[:500]

    # `skipped-local-backend` is a correct no-op, not a failure. Everything else
    # that is not `ok` means the archive may not have landed.
    ok = verdict in ("ok", "skipped-local-backend") or (
        lane == "local" and verdict == "nothing-to-archive")

    # The transcripts copy is the fleet lane's second leg: the per-box lane carries none.
    tr = (_transcripts_leg() if lane == "fleet" else
          {"verdict": "not-run", "ok": True, "detail": "", "copied": None,
           "copied_gib": None, "failed": None})

    backend = _backend()
    prune = None
    if backend is not None and verdict == "ok":
        try:
            prune = prune_old_snapshots(backend, args.prefix, lane,
                                        result_json.get("archive_key"), _keep_count())
        except Exception as exc:    # the marker below must still be written
            prune = {"skipped": f"prune raised {type(exc).__name__}: {str(exc)[:200]}"}
    if backend is not None:
        try:
            marker = {
                "status": "ok" if ok else "failed",
                "claimed_at": started,
                "finished_at": _now_utc().isoformat(timespec="seconds"),
                "claimed_by_agent": os.environ.get("MIND_AGENT") or "unknown",
                "verdict": verdict,
                "archive_key": result_json.get("archive_key"),
                "receipt_key": result_json.get("receipt_key"),
                "file_count": result_json.get("files"),
                "archive_bytes": result_json.get("archive_bytes"),
                "transcripts_verdict": tr["verdict"],
                "transcripts_copied": tr.get("copied"),
                "transcripts_gib": tr.get("copied_gib"),
                "prune": prune,
            }
            # : the copier's failed count joins the marker only when
            # it is above 0, so a marker this script wrote before the fix and a
            # run with no failures both stay key-for-key as they were, and the
            # error classes themselves ride in the Investigate Detail (the
            # marker is a store object, not a diagnostic surface).
            if tr.get("failed"):
                marker["transcripts_failed"] = tr["failed"]
            if lane == "local":
                for k in ("transcripts_verdict", "transcripts_copied",
                          "transcripts_gib", "transcripts_failed"):
                    marker.pop(k, None)
                marker.update(_lane_fields(lane),
                              agents_run_here=result_json.get("agents_run_here"))
            _write_marker(backend, _marker_key(backend, args.prefix, lane), marker)
        except Exception as exc:
            print(f"[cold-snapshot-tick] marker write failed: {exc}", file=sys.stderr)

    # ONE Investigate covering whichever legs failed. Filing per-leg would be
    # worse than it looks: `_file_investigate` dedups on ORIGIN_SIGNAL, so a
    # failing snapshot would swallow a failing transcripts copy and the second
    # failure would be invisible for DEDUP_HOURS.
    failed_legs = ([] if ok else [f"snapshot verdict={verdict}"]) + \
                  ([] if tr["ok"] else [f"transcripts verdict={tr['verdict']}"])
    if failed_legs:
        _file_investigate(
            "; ".join(failed_legs),
            "\n".join(x for x in (detail, tr.get("detail")) if x)
            or "no detail captured", **_investigate_kwargs(lane))
    print(json.dumps({"op": "cold-snapshot-run", "verdict": verdict,
                      "archive_key": result_json.get("archive_key"),
                      "file_count": result_json.get("files"),
                      "transcripts_verdict": tr["verdict"],
                      "transcripts_copied": tr.get("copied"),
                      "pruned": (prune or {}).get("pruned"), **_lane_fields(lane)}))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tick", action="store_true",
                    help="decide + claim + spawn the run detached (default)")
    ap.add_argument("--run", action="store_true",
                    help="execute the snapshot and record its verdict (spawned by --tick)")
    ap.add_argument("--dry-run", action="store_true",
                    help="report the cadence decision only; claim nothing, spawn nothing")
    ap.add_argument("--check", action="store_true",
                    help="read-only health verdict on the marker (exit 0 healthy, "
                         "1 not on cadence, 3 the check broke); claims nothing")
    ap.add_argument("--file", action="store_true",
                    help="with --check: file the deduped Investigate when not healthy")
    ap.add_argument("--prefix", default=DEFAULT_PREFIX,
                    help=f"key prefix under the env root (default: {DEFAULT_PREFIX})")
    ap.add_argument("--lane", choices=("fleet", "local"), default="fleet",
                    help="fleet: the one fleet-wide snapshot (default). local: this box's "
                         "machine-local agent files, claimed per box (g-115-16885 F1)")
    args = ap.parse_args()
    if args.check:
        # Outside the fail-open net below: the exit code IS the answer here.
        return do_check(args)
    try:
        return do_run(args) if args.run else _tick_with_deadline(args, TICK_DEADLINE_S)
    except Exception as exc:      # fail-open — never abort productivity-check
        print(f"[cold-snapshot-tick] {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
