#!/usr/bin/env python3
"""Is anything running on this box? The BOX question, answered from what every Body writes.

WHY THIS EXISTS (g-115-8657, guard-5821). ``agent-state`` answers a different
question: "is this AGENT's REDUCER loop running?". A worker Body never writes it
(the reducer owns the RUNNING/IDLE transition and the runner claim), so a box
whose only Body is a worker reads IDLE for as long as that worker loops. The
file name promises box liveness; the file records reducer state. A reader who
asks "is anything running here?" through it gets IDLE, and IDLE reads as
"safe to touch" -- the dangerous direction. Measured 2026-09-02: six busy boxes
probed through it, six IDLE, four of them mid-execution.

WHAT IT READS. Only what a worker Body DOES write, never anything gated on
RUNNING or on a reducer-only claim (guard-2676: such a part is not degraded in a
worker, it is inert):

  * the per-Body heartbeat CARRIER (``body-heartbeat-<sid>.json``). Its ``host``
    field is the box enumeration, ``body_state`` says finished-or-not, ``ts`` is
    the liveness clock. Read from the store of record, so a box is answerable
    from ANY vantage; read from the local checkout too when the box is this one,
    because a Body writes its carrier locally BEFORE it is published and the
    local file therefore cannot lag the Body it describes.
  * the per-session ``body-heartbeat`` tick file (local only, this box only).
    The same writer family as the carrier, so a second look and not an
    independent one; its value is that it needs no store and no host match.

ONE PREDICATE PER QUESTION (guard-2783). The freshness window, the closed-state
set and the parked state are ``worker_stall``'s own constants, and the carrier
enumeration is its ``enumerate_carriers``. A second copy would drift from the
classifier the watchdog actually trusts.

THE ANSWER IS A FLOOR, NEVER A CENSUS (g-115-8657), so it has three values and no IDLE:

  BUSY       >= 1 positive signal: a fresh carrier that is not finished, or a
             fresh local tick. Exit 0.
  NONE_SEEN  the scan was readable and saw no live Body. Exit 1. This is NOT
             "idle": a Body inside one unit longer than the window carries an
             older carrier, a forked worktree's carrier never reaches this
             checkout or the store, and a Body wrongly marked closed stops
             writing liveness at all (guard-7933).
  UNKNOWN    a read could not rule a Body out (unreadable carriers, or the
             store could not answer for another box). Exit 2. Callers that gate
             a destructive step refuse on 0 and on 2, never proceed on 1 alone.

Exit 0 means "the answer to *is anything running* is yes", so
``if bash core/scripts/box-busy.sh; then`` reads the way it should.

SIBLINGS (g-115-8657): ``fleet-live-bodies.sh`` lists every Body a ceremony must
reach across the fleet and exits 0 always, so no gate can refuse on it (g-115-9008);
``runner-liveness-evidence.sh`` asks whether one agent's reducer process is alive
(g-357-51). Neither answers one box with a verdict a gate can refuse on.

A GATE ASKS ABOUT ONE TREE, AND ASKS LOCALLY (g-115-15225). A step gated on one
checkout (an update, a restart, a snapshot window, a seed plant) takes two inputs:

  --local-only        scan this checkout's carriers and ticks and never read the store of
                      record. The store scan takes seconds (about 4 s for 390 carriers) and
                      needs the store up; a gate on one checkout needs neither. A Body writes
                      its carrier here before it is published, so this checkout cannot lag
                      the Bodies that run in it. A Body in ANOTHER checkout of the same box is
                      not seen, and a NONE_SEEN says so in a caveat.
  --agents-root DIR   scan DIR (another tree on this box, such as a seed destination) in place
                      of this checkout. Implies --local-only: the store of record belongs to
                      this deployment and says nothing about DIR. A DIR that is not a
                      directory is UNKNOWN, never NONE_SEEN: a typo reads like an empty tree.

There is NO environment variable for either, on purpose. A gate that takes its scan root
from the environment is disabled by one stale export and nothing prints that (guard-3925), so
a consumer that has a root of its own passes it as the flag, where its command line shows it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SCRIPTS = Path(__file__).resolve().parent
for _p in (str(SCRIPTS), str(SCRIPTS.parent.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import worker_stall as ws  # noqa: E402  (one predicate per question, guard-2783)

V_BUSY = "BUSY"
V_NONE_SEEN = "NONE_SEEN"
V_UNKNOWN = "UNKNOWN"
EXIT_CODES = {V_BUSY: 0, V_NONE_SEEN: 1, V_UNKNOWN: 2}

# A carrier's own status on the box question.
S_LIVE = "live"
S_PARKED = "parked"          # up but deliberately dormant: still a Body on the box
S_CLOSED = "closed"          # finished: a fresh carrier of a closed Body is not running
S_STALE = "stale"
S_UNREADABLE = "unreadable"  # a carrier of this host whose ts cannot be parsed
RUNNING_STATUSES = frozenset({S_LIVE, S_PARKED})

WINDOW_MINUTES = ws.DEFAULT_STALE_MINUTES

FLOOR_NOTE = (
    "A floor, not a census: a Body inside one unit longer than {w:.0f} min carries an "
    "older carrier, a forked worktree's carrier is invisible to this probe, and a Body "
    "wrongly marked closed writes no liveness at all (guard-7933). "
    "NONE_SEEN is not 'idle' -- read the execution-diary head of the agents you expect "
    "here before treating the box as quiet."
)
STATE_NOTE = (
    "agent-state is not evidence either way: a worker Body never writes it (guard-5821)."
)

Enumerate = Callable[[Path], Tuple[List[Dict[str, Any]], Dict[str, Any]]]


def same_host(doc: Dict[str, Any], host: str) -> bool:
    """A carrier belongs to ``host`` when its ``host`` or ``machine_id`` matches,
    case-insensitively. An empty field never matches an empty query."""
    want = (host or "").strip().lower()
    if not want:
        return False
    return want in {
        str(doc.get("host") or "").strip().lower(),
        str(doc.get("machine_id") or "").strip().lower(),
    }


def classify_carrier(
    doc: Dict[str, Any], now: dt.datetime, window_minutes: float = WINDOW_MINUTES
) -> Tuple[str, Optional[int]]:
    """(status, age_s) of ONE carrier on the box question. Pure; no I/O."""
    raw = doc.get("ts")
    ts = ws._parse_iso(str(raw)) if raw else None
    if ts is None:
        return S_UNREADABLE, None
    age_s = int((now - ts).total_seconds())
    if age_s > window_minutes * 60.0:
        return S_STALE, age_s
    state = str(doc.get("body_state") or "").strip()
    if state in ws.CLOSED_BODY_STATES:
        return S_CLOSED, age_s
    if state == ws.PARKED_BODY_STATE:
        return S_PARKED, age_s
    return S_LIVE, age_s


def local_carriers(agents_root: Path) -> Tuple[List[Dict[str, Any]], int]:
    """Every carrier file in THIS checkout, with a count of the unreadable ones."""
    rows: List[Dict[str, Any]] = []
    errors = 0
    for p in sorted(agents_root.glob("*/session/body-heartbeat-*.json")):
        sid = p.name[len("body-heartbeat-"):-len(".json")]
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("carrier is not a JSON object")
        except Exception:
            doc = {}
            errors += 1
        rows.append({"agent": p.parent.parent.name, "sid": sid, "doc": doc})
    return rows, errors


def local_ticks(
    agents_root: Path, now: dt.datetime, window_minutes: float = WINDOW_MINUTES
) -> List[Dict[str, Any]]:
    """Per-session tick files in THIS checkout whose mtime is inside the window."""
    out: List[Dict[str, Any]] = []
    for p in sorted(agents_root.glob("*/sessions/*/body-heartbeat")):
        try:
            mtime = dt.datetime.fromtimestamp(p.stat().st_mtime)
        except OSError:
            continue
        age_s = int((now - mtime).total_seconds())
        if age_s <= window_minutes * 60.0:
            out.append({"agent": p.parent.parent.parent.name, "sid": p.parent.name, "age_s": age_s})
    return out


def _merge(bodies: Dict[Tuple[str, str], Dict[str, Any]], agent: str, sid: str,
           via: str, **fields: Any) -> None:
    """One row per (agent, sid); a Body seen twice keeps its freshest age and both sources."""
    row = bodies.setdefault((agent, sid), {"agent": agent, "sid": sid, "seen_via": []})
    if via not in row["seen_via"]:
        row["seen_via"].append(via)
    for key, val in fields.items():
        if val in (None, ""):
            continue
        if key == "age_s" and row.get("age_s") is not None and row["age_s"] <= val:
            continue
        row[key] = val


def collect(
    host: str,
    *,
    agents_root: Path,
    this_host: str,
    now: Optional[dt.datetime] = None,
    enumerate_fn: Optional[Enumerate] = None,
    window_minutes: float = WINDOW_MINUTES,
    my_sid: str = "",
    local_only: bool = False,
) -> Dict[str, Any]:
    """Build the box report for ``host``. Exit-code-free; ``main`` maps the verdict.

    ``local_only`` never calls ``enumerate_fn``: the scan is ``agents_root`` and nothing else."""
    now = now or dt.datetime.now()
    enumerate_fn = enumerate_fn or ws.enumerate_carriers
    this_box = (host or "").strip().lower() == (this_host or "").strip().lower()

    bodies: Dict[Tuple[str, str], Dict[str, Any]] = {}
    status_of: Dict[Tuple[str, str], str] = {}
    on_host = {S_LIVE: 0, S_PARKED: 0, S_CLOSED: 0, S_STALE: 0, S_UNREADABLE: 0}
    gaps: List[str] = []
    caveats: List[str] = []
    sources: Dict[str, Any] = {}

    def take_carrier(agent: str, sid: str, doc: Dict[str, Any], via: str) -> None:
        status, age_s = classify_carrier(doc, now, window_minutes)
        key = (agent, sid)
        # A finished Body's status outranks a duplicate sighting of a live-looking one.
        prior = status_of.get(key)
        if prior is None:
            on_host[status] += 1
        if prior is None or status == S_CLOSED:
            status_of[key] = status
        _merge(bodies, agent, sid, via, host=doc.get("host"), role=doc.get("role"),
               body_state=doc.get("body_state"), age_s=age_s,
               last_progress_at=doc.get("last_progress_at"),
               last_progress_kind=doc.get("last_progress_kind"))
        if status == S_UNREADABLE:
            gaps.append(f"carrier {agent}/{sid[:8]} is on this host but its ts cannot be read")

    # 1. THIS checkout: the local files cannot lag the Bodies that write them.
    if this_box:
        if not agents_root.is_dir():
            # A glob over a missing tree returns nothing without an error, which reads as an empty box.
            gaps.append(f"agents root {agents_root} is not a directory; nothing could be read from it")
        rows, errors = local_carriers(agents_root)
        sources["local_carriers"] = {"scanned": len(rows), "read_errors": errors}
        for r in rows:
            if same_host(r["doc"], host):
                take_carrier(r["agent"], r["sid"], r["doc"], "carrier:local")
        if errors:
            gaps.append(f"{errors} local carrier file(s) unreadable; one could belong to a Body here")
        ticks = local_ticks(agents_root, now, window_minutes)
        sources["local_ticks"] = {"fresh": len(ticks)}
        for t in ticks:
            _merge(bodies, t["agent"], t["sid"], "tick:local", age_s=t["age_s"])

    def running(key: Tuple[str, str]) -> bool:
        if status_of.get(key) in RUNNING_STATUSES:
            return True
        # A tick with no carrier verdict is a Body; a tick of a finished Body is its close stamp.
        return key not in status_of and "tick:local" in bodies[key]["seen_via"]

    # 2. The store of record: another box's Bodies, and other checkouts of this one.
    already_busy = this_box and any(running(k) for k in bodies)
    if already_busy:
        sources["store"] = {"read": False, "why": "skipped: local evidence already answers BUSY"}
    elif local_only:
        # A gate on one tree asks locally: the store scan takes seconds and needs the store up.
        sources["store"] = {"read": False, "why": "not read: local-only scan requested"}
        if this_box:
            caveats.append(f"store of record not read (local-only); only {agents_root} was scanned, "
                           "so a Body in another checkout of this box is not ruled out")
        else:
            gaps.append(f"a local-only scan cannot answer for another box ({host!r}; this box is {this_host!r})")
    else:
        try:
            srows, meta = enumerate_fn(agents_root)
            err = None
        except Exception as exc:  # a read that cannot run must not look like an empty box
            srows, meta, err = [], {}, f"{type(exc).__name__}: {exc}"
        authoritative = err is None and meta.get("read_via") == "authoritative" and bool(meta.get("complete"))
        # A carrier that parsed to something other than a JSON object names no host, so it cannot be
        # ruled out: count it with the unreadable ones, as the local scan does. The enumerator hands a
        # parsed non-object through as `doc` WITHOUT counting it, and `.get` on it would crash this scan.
        objects = [(r, r["doc"]) for r in srows if isinstance(r.get("doc"), dict)]
        not_objects = len(srows) - len(objects)
        sources["store"] = {
            "read": err is None, "read_via": meta.get("read_via"), "complete": bool(meta.get("complete")),
            "carriers_scanned": len(srows),
            "carrier_read_errors": (meta.get("carrier_read_errors") or 0) + not_objects,
            "error": err or meta.get("reason"),
        }
        for r, doc in objects:
            if doc and same_host(doc, host):
                take_carrier(str(r.get("agent")), str(r.get("sid")), doc, "carrier:store")
        if not authoritative:
            why = err or meta.get("reason") or "store not readable"
            (caveats if this_box else gaps).append(
                f"store of record unread ({why}); " + (
                    "this box's own checkout was scanned locally" if this_box
                    else "another box's Bodies cannot be ruled out"))
        elif sources["store"]["carrier_read_errors"]:
            gaps.append(f"{sources['store']['carrier_read_errors']} store carrier(s) unreadable; "
                        "one could belong to a Body on this host")
        if srows and not sum(on_host.values()):
            # A name no carrier ever used reads exactly like an empty box: say what the store DOES know.
            known = sorted({str(d.get("host")) for _, d in objects if d.get("host")})
            sources["store"]["known_hosts"] = known
            caveats.append(f"no carrier of any age names host {host!r} (never published, a typo, or an FQDN); "
                           f"hosts the store knows: {', '.join(known[:40])}")

    live = []
    for key, row in sorted(bodies.items()):
        row["status"] = status_of.get(key, "tick")
        row["self"] = bool(my_sid) and key[1] == my_sid
        if running(key):
            live.append(row)

    if live:
        verdict = V_BUSY
        gaps = []  # positive evidence outranks every gap
    else:
        verdict = V_UNKNOWN if gaps else V_NONE_SEEN
    return {
        "host": host,
        "this_box": this_box,
        "agents_root": str(agents_root),
        "local_only": bool(local_only),
        "verdict": verdict,
        "window_minutes": window_minutes,
        "bodies_live": len(live),
        "bodies_other_than_me": len([r for r in live if not r["self"]]),
        "bodies": live,
        "carriers_on_host": on_host,
        "sources": sources,
        "gaps": gaps,
        "caveats": caveats,
        "note": FLOOR_NOTE.format(w=window_minutes),
        "agent_state_note": STATE_NOTE,
    }


def render_text(out: Dict[str, Any]) -> str:
    where = "this box" if out["this_box"] else "other box"
    n = out["bodies_live"]
    head = f"BOX {out['host']} ({where}): {out['verdict']}"
    if n:
        me = n - out["bodies_other_than_me"]
        head += f" - {n} live Bod{'y' if n == 1 else 'ies'}" + (f" ({me} is this session)" if me else "")
    lines = [head]
    if out["bodies"]:
        lines.append(f"  {'AGENT':9} {'SID':9} {'ROLE':8} {'STATE':8} {'AGE':>6}  {'LAST PROGRESS':26} SEEN VIA")
        for r in out["bodies"]:
            prog = f"{r.get('last_progress_kind') or '-'} @ {r.get('last_progress_at') or '-'}"
            age = f"{r['age_s']}s" if r.get("age_s") is not None else "-"
            lines.append(
                f"  {r['agent']:9} {r['sid'][:8]:9} {str(r.get('role') or '-'):8} "
                f"{str(r.get('body_state') or '-'):8} {age:>6}  {prog:26} {','.join(r['seen_via'])}"
                + ("  <- you" if r.get("self") else ""))
    for g in out["gaps"]:
        lines.append(f"  ! {g}")
    for c in out["caveats"]:
        lines.append(f"  ~ {c}")
    lines += ["", _scanned_line(out), out["note"], out["agent_state_note"]]
    return "\n".join(lines)


def _scanned_line(out: Dict[str, Any]) -> str:
    """What the verdict rests on, so a NONE_SEEN is never a bare zero (rb-245, guard-1922)."""
    src = out["sources"]
    parts = []
    if "local_carriers" in src:
        parts.append(f"local {src['local_carriers']['scanned']} carrier(s), "
                     f"{src['local_ticks']['fresh']} fresh tick(s) under {out['agents_root']}")
    st = src.get("store", {})
    if st.get("read"):
        parts.append(f"store {st['carriers_scanned']} carrier(s) [{st.get('read_via')}"
                     f"{'' if st.get('complete') else ', incomplete'}]")
    else:
        parts.append(f"store not read ({st.get('why') or st.get('error')})")
    host = ", ".join(f"{k} {v}" for k, v in out["carriers_on_host"].items())
    return f"scanned: {'; '.join(parts)}. On this host: {host}."


def _agents_root() -> Path:
    from _paths import agents_root

    return agents_root()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Is anything running on this box? BUSY / NONE_SEEN / UNKNOWN (never IDLE).")
    ap.add_argument("--host", default=None, help="box to ask about (default: this box)")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    ap.add_argument("--local-only", action="store_true",
                    help="scan this checkout's carriers and ticks only; never read the store of record")
    ap.add_argument("--agents-root", default=None, metavar="DIR",
                    help="scan DIR (another tree on this box) in place of this checkout; implies --local-only")
    args = ap.parse_args(argv)
    if args.agents_root is not None and not args.agents_root.strip():
        # An empty path is the current directory to Path(), or this checkout to a falsy test: both
        # answer a question nobody asked. Exit 2 is this probe's UNKNOWN, so a gate refuses.
        ap.error("--agents-root needs a directory")

    try:
        this_host = socket.gethostname()
        out = collect(
            args.host or this_host,
            agents_root=Path(args.agents_root) if args.agents_root else _agents_root(),
            this_host=this_host,
            enumerate_fn=ws.enumerate_carriers,
            my_sid=os.environ.get("MIND_SID", ""),
            local_only=bool(args.local_only or args.agents_root),
        )
        print(json.dumps(out, indent=2) if args.json else render_text(out))
        return EXIT_CODES[out["verdict"]]
    except Exception as exc:
        # Python exits 1 on an uncaught exception, and 1 is NONE_SEEN: a crash would read as
        # "nothing seen", the one answer a gate on a destructive step would act on. A failure to
        # produce a verdict is UNKNOWN, said on stderr and on stdout so the exit code and the
        # printed verdict agree. (A crash before main() runs is the wrapper's to catch.)
        msg = f"{type(exc).__name__}: {exc}"
        print(f"box-busy: could not produce a verdict ({msg})", file=sys.stderr)
        print(json.dumps({"host": args.host, "verdict": V_UNKNOWN, "error": msg}) if args.json
              else f"BOX {args.host or 'this box'}: {V_UNKNOWN} - could not produce a verdict ({msg})")
        return EXIT_CODES[V_UNKNOWN]


if __name__ == "__main__":
    sys.exit(main())
