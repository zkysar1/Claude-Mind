#!/usr/bin/env python3
"""blocker-escalation-due -- which aged blockers are due a user escalation (precheck Phase 0.5b.1).

aspirations-precheck used to work this out by hand every iteration, from about 50
lines of pseudocode: walk the `known_blockers` working-memory slot, normalize the
legacy shape, age each unresolved blocker, look up its newest entry in the
`proactive_escalation_log` slot and apply the re-send cooldown. All of that is
arithmetic, so it lives here. Sending the notification stays with the caller, who
adds the one sentence a script cannot write (what would unblock it).

    bash core/scripts/blocker-escalation-due.sh [--json]
    bash core/scripts/blocker-escalation-due.sh --record <blocker-id>

The first form prints one block per DUE blocker (subject plus message body) and
writes nothing. `--record` appends `{"blocker_id": <id>, "sent_at": <now>}` to the
`proactive_escalation_log` slot after the caller has sent the notification, so the
cooldown lookup and the log write key on the SAME normalized id.

Rules, unchanged from the pseudocode:
  - only blockers whose `resolution` is null are considered;
  - LEGACY-SHAPE TOLERANCE (g-115-3348): the documented schema names the fields
    `blocker_id` and `detected_at` (handoff-working-memory.md), but blockers made
    before that fix carry create-blocker.py's `id` / `created_at`. Both readings
    here normalize once: `blocker_id or id`, `detected_at or created_at`. Do not
    flip to the legacy names: infra-health.py streak blockers use `blocker_id`.
    A blocker with no parseable stamp cannot be aged and is listed under
    `unaged` (before g-115-3348 such blockers were silently never escalated);
  - first fire at `proactive_escalation.blocker_age_hours` of age;
  - re-send only after `proactive_escalation.re_escalation_hours` (default 24)
    since the NEWEST log entry for that id (g-115-2400: one threshold for both
    roles demanded a repeat email every two hours). Entries that /notify-user
    Step 3 appends for any outbound notification naming the id count too.
  - when `proactive_escalation.blocker_age_hours` is unset, the lane is off.

    bash core/scripts/blocker-escalation-due.sh --resolve [--apply] [--json]

`--resolve` runs precheck Phase 0.5b's resolution pass first (item 367), the loop
the model used to work by hand, then ages what is left as above. For each
unresolved blocker:
  - its `unblocking_goal` has status `completed` (live stores, evicted-goal
    census, then the archive) -> resolved;
  - else its probe component is an explicit `component` field, or the suffix of a
    `streak-<component>` id (infra-health.py's streak blockers). A guessed name is
    never probed: `infra-health.sh check` auto-creates an entry for any component
    it is given;
  - `infra-health.sh check <component>` -> `ok` resolves; `no_probe` resolves
    once `detected_at` is older than `proactive_escalation.no_probe_expiry_hours`
    (default 24; this replaced a 3-session rule whose `detected_session` field
    create-blocker.py never writes), else it is listed in `no_probe_waiting`;
    any other status, or a probe that fails to run, is left open and listed in
    `needs_probe` with the fields the caller needs;
  - with no component there is nothing to probe, which is the same unknown as
    `no_probe`: it resolves on the same expiry, else it is listed in
    `no_component`. Every create-blocker.py blocker is of this kind, so without
    the expiry one whose unblocking goal never completes would hold its goals
    for good. A failure that still stands files a fresh blocker;
  - a blocker with no id is listed in `no_id` and left open: a resolution is
    written back by id.
Without `--apply` nothing is probed or written (rows with a component show
status `not_probed`). With `--apply` it writes the `phase-0.5b-blockers` start
marker, re-reads the slot and sets `resolution` on the resolved ids only (one
`wm-set.sh known_blockers` write), and writes the end marker unless the caller
still has work (a `due` row or a `provisionable` row) or the marker did not
land: then `phase_end` reads `pending` and the caller writes it.

Exit 0 on an answer (no due blockers included), 1 when a working-memory slot
or the goal store cannot be read or decoded, or the slot write fails (a blind
read is never reported as "nothing due", and nothing is resolved on one), 2 on
usage. With `--resolve`, a goal store that cannot be read still prints the due
list: ageing needs only the slots.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402  (needs the path insert above)

LOG_SLOT = "proactive_escalation_log"
DEFAULT_RE_ESCALATION_HOURS = 24.0
DEFAULT_NO_PROBE_EXPIRY_HOURS = 24.0
PHASE = "phase-0.5b-blockers"
PROBE_TIMEOUT_S = 180  # infra-health caps one probe script at 120 s


class SlotError(Exception):
    pass


class StoreError(Exception):
    pass


def parse_ts(value):
    """ISO stamp -> naive datetime (aware stamps are converted to UTC), or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is not None:
        d = d.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return d


def _proactive_block():
    import yaml
    cfg = yaml.safe_load((PROJECT_ROOT / "core" / "config" / "aspirations.yaml")
                         .read_text(encoding="utf-8")) or {}
    return cfg.get("proactive_escalation") or {}


def load_config():
    """(blocker_age_hours or None, re_escalation_hours) from core/config/aspirations.yaml."""
    try:
        pe = _proactive_block()
    except Exception as exc:
        sys.stderr.write(f"blocker-escalation-due: config load failed ({exc}); lane off\n")
        return None, DEFAULT_RE_ESCALATION_HOURS
    age = pe.get("blocker_age_hours")
    age = float(age) if isinstance(age, (int, float)) and age > 0 else None
    re_h = pe.get("re_escalation_hours")
    re_h = float(re_h) if isinstance(re_h, (int, float)) and re_h > 0 else DEFAULT_RE_ESCALATION_HOURS
    return age, re_h


def read_slot(slot):
    """A working-memory slot as a list. Empty slot -> []. Unreadable -> SlotError."""
    try:
        import _rt
        raw = _rt.wm_read(slot=slot, as_json=True)
    except Exception as exc:
        raise SlotError(f"{slot} could not be read: {exc}") from exc
    if (raw or "").strip() in ("", "null"):
        return []
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SlotError(f"{slot} is not JSON: {exc}") from exc
    if data is None:
        return []
    if not isinstance(data, list):
        raise SlotError(f"{slot} is not a list")
    return data


def due_escalations(blockers, log, age_hours, re_hours, now):
    """-> {"due": [...], "cooling": [...], "young": [...], "unaged": [...]}."""
    out = {"due": [], "cooling": [], "young": [], "unaged": []}
    if age_hours is None:
        return out
    newest = {}
    for e in log or []:
        if not isinstance(e, dict):
            continue
        t = parse_ts(e.get("sent_at"))
        bid = e.get("blocker_id")
        if t is not None and bid is not None and (bid not in newest or t > newest[bid]):
            newest[bid] = t
    for b in blockers or []:
        if not isinstance(b, dict) or b.get("resolution") is not None:
            continue
        bid = b.get("blocker_id") or b.get("id")
        detected = parse_ts(b.get("detected_at") or b.get("created_at"))
        if detected is None:
            out["unaged"].append(bid)
            continue
        age = (now - detected).total_seconds() / 3600.0
        if age < age_hours:
            out["young"].append(bid)
            continue
        last = newest.get(bid)
        if last is not None and (now - last).total_seconds() / 3600.0 < re_hours:
            out["cooling"].append(bid)
            continue
        reason = b.get("reason") or b.get("failure_reason")
        out["due"].append({
            "blocker_id": bid,
            "age_hours": round(age, 1),
            "last_escalation": last.strftime("%Y-%m-%dT%H:%M:%S") if last else None,
            "subject": f"Blocker persisting {age:.0f}h: {reason}",
            "message": (f"Blocker {bid} has been active for {age:.0f} hours.\n"
                        f"Type: {b.get('type')}\n"
                        f"Affected goals: {b.get('affected_goals')}\n"
                        f"Unblocking goal: {b.get('unblocking_goal')}\n\n"
                        "The one thing that would unblock this:\n"),
        })
    return out


def record(blocker_id, now):
    payload = json.dumps({"blocker_id": blocker_id, "sent_at": now.strftime("%Y-%m-%dT%H:%M:%S")})
    p = subprocess.run(bash_cmd(SCRIPTS / "wm-append.sh", LOG_SLOT), input=payload,
                       capture_output=True, text=True)
    return p.returncode == 0, payload, (p.stderr or "").strip()


# ---- --resolve: precheck Phase 0.5b's resolution pass ------------------------

def load_no_probe_expiry():
    try:
        h = _proactive_block().get("no_probe_expiry_hours")
    except Exception:
        return DEFAULT_NO_PROBE_EXPIRY_HOURS
    return float(h) if isinstance(h, (int, float)) and h > 0 else DEFAULT_NO_PROBE_EXPIRY_HOURS


def blocker_component(b):
    """The infra-health component to probe, or None. Never a guess (see the docstring)."""
    c = b.get("component")
    if isinstance(c, str) and c.strip():
        return c.strip()
    bid = b.get("blocker_id") or b.get("id")
    if isinstance(bid, str) and bid.startswith("streak-") and len(bid) > len("streak-"):
        return bid[len("streak-"):]
    return None


def _asps(raw):
    data = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw or [])
    if isinstance(data, dict):
        data = data.get("aspirations") or []
    if not isinstance(data, list):
        raise ValueError("aspirations read is neither a list nor an envelope")
    return [a for a in data if isinstance(a, dict)]


def read_goal_statuses(goal_ids):
    """{goal_id: status} for the ids asked. A live read failure raises StoreError.

    Live records win; an id evicted into an aspiration's census takes the census
    bucket; the archive (a completed aspiration's goals) is read last and fails
    open, as dependency-timeout-check.py does: losing it only leaves a blocker open.
    """
    import _rt
    from _goal_census import census_evicted_ids
    want, out = set(goal_ids), {}
    for source in ("world", "agent"):
        try:
            asps = _asps(_rt.aspirations_read(source=source, active=True))
        except Exception as exc:
            raise StoreError(f"aspirations read ({source}) failed: {exc}") from exc
        for a in asps:
            for g in a.get("goals") or []:
                if isinstance(g, dict) and g.get("id") in want and g.get("status"):
                    out[g["id"]] = g["status"]
            for status, ids in census_evicted_ids(a).items():
                for gid in ids:
                    if gid in want:
                        out.setdefault(gid, status)
    for source in ("world", "agent"):
        try:
            asps = _asps(_rt.aspirations_read(source=source, archive=True))
        except Exception as exc:
            sys.stderr.write(f"blocker-escalation-due: {source} archive read failed ({exc}); "
                             "archived unblocking goals stay unresolved this run\n")
            continue
        for a in asps:
            for g in a.get("goals") or []:
                if isinstance(g, dict) and g.get("id") in want and g.get("status"):
                    out.setdefault(g["id"], g["status"])
    return out


def run_probe(component):
    """`infra-health.sh check <component>` -> its JSON dict; status probe_error if it did not answer."""
    try:
        p = subprocess.run(bash_cmd(SCRIPTS / "infra-health.sh", "check", component),
                           capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        return {"status": "probe_error", "error": str(exc)[:200]}
    for line in reversed((p.stdout or "").strip().splitlines()):
        try:
            res = json.loads(line)
        except ValueError:
            continue
        if isinstance(res, dict) and isinstance(res.get("status"), str):
            return res
        break
    return {"status": "probe_error",
            "error": f"rc={p.returncode}: " + ((p.stderr or p.stdout or "").strip()[:200] or "no JSON")}


def empty_resolution():
    return {"resolved": [], "needs_probe": [], "no_component": [], "no_probe_waiting": [],
            "no_id": []}


def resolve_blockers(blockers, goal_status, probe, expiry_hours, now):
    """-> the lists of empty_resolution(), filled.

    `probe` is None on a dry run: nothing is probed and rows with a component are
    listed in needs_probe as `not_probed`.
    """
    out = empty_resolution()
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S")

    def expired(b, row, why):
        """Clear a blocker nothing can probe once it is past the expiry -> True, else False."""
        detected = parse_ts(b.get("detected_at") or b.get("created_at"))
        age = None if detected is None else (now - detected).total_seconds() / 3600.0
        if age is None or age < expiry_hours:
            row["hours_to_expiry"] = None if age is None else round(expiry_hours - age, 1)
            return False
        out["resolved"].append({"blocker_id": row["blocker_id"], "resolution":
                                f"{why}: cleared after {expiry_hours:g}h expiry "
                                f"(fail-open) ({stamp})"})
        return True

    for b in blockers or []:
        if not isinstance(b, dict) or b.get("resolution") is not None:
            continue
        bid = b.get("blocker_id") or b.get("id")
        ug = b.get("unblocking_goal")
        ug_status = goal_status.get(ug) if ug else None
        row = {"blocker_id": bid, "type": b.get("type"),
               "reason": b.get("reason") or b.get("failure_reason"),
               "affected_skills": b.get("affected_skills"),
               "affected_goals": b.get("affected_goals"),
               "unblocking_goal": ug, "unblocking_goal_status": ug_status}
        if bid is None:
            out["no_id"].append(row)
            continue
        if ug and ug_status == "completed":
            out["resolved"].append({"blocker_id": bid, "resolution":
                                    f"unblocking_goal_completed: {ug} ({stamp})"})
            continue
        comp = blocker_component(b)
        if comp is None:
            if not expired(b, row, "no_component"):
                out["no_component"].append(row)
            continue
        row["component"] = comp
        if probe is None:
            out["needs_probe"].append(dict(row, status="not_probed"))
            continue
        res = probe(comp)
        status = res.get("status")
        row["status"] = status
        row["probe"] = {k: res[k] for k in ("error", "summary") if res.get(k)}
        if status == "ok":
            out["resolved"].append({"blocker_id": bid, "resolution":
                                    f"probe_ok: infra-health.sh check {comp} ({stamp})"})
        elif status == "no_probe":
            if not expired(b, row, "no_probe"):
                out["no_probe_waiting"].append(row)
        else:
            out["needs_probe"].append(row)
    return out


def write_slot(blockers):
    p = subprocess.run(bash_cmd(SCRIPTS / "wm-set.sh", "known_blockers"),
                       input=json.dumps(blockers), capture_output=True, text=True)
    return p.returncode == 0, (p.stderr or "").strip()


def apply_resolutions(resolved):
    """Re-read the slot and set `resolution` on the resolved ids only -> (ok, n, error).

    A read-merge-write: entries added or resolved since the first read are kept
    as they now are. A re-read failure raises SlotError, so nothing is written.
    """
    want = {r["blocker_id"]: r["resolution"] for r in resolved}
    fresh = read_slot("known_blockers")
    n = 0
    for b in fresh:
        if (isinstance(b, dict) and b.get("resolution") is None
                and (b.get("blocker_id") or b.get("id")) in want):
            b["resolution"] = want[b.get("blocker_id") or b.get("id")]
            n += 1
    if n == 0:
        return True, 0, None
    ok, err = write_slot(fresh)
    return ok, (n if ok else 0), (err or None)


def phase_marker(kind, note=None):
    """Write a `phase-0.5b-blockers` diary marker; True when it landed (never raises)."""
    args = [kind, PHASE] + (["--note", note] if note else [])
    try:
        p = subprocess.run(bash_cmd(SCRIPTS / "execution-diary.sh", *args),
                           capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return False
    return p.returncode == 0


def render_resolve(rs):
    lines = [f"▸ blocker resolution: resolved={len(rs['resolved'])} "
             f"needs_probe={len(rs['needs_probe'])} no_component={len(rs['no_component'])} "
             f"no_probe_waiting={len(rs['no_probe_waiting'])} applied={rs['applied']} "
             f"written={rs['written']}"]
    lines += [f"RESOLVED {r['blocker_id']}: {r['resolution']}" for r in rs["resolved"]]
    for r in rs["needs_probe"]:
        lines.append(f"NEEDS PROBE {r['blocker_id']}: component={r['component']} "
                     f"status={r['status']} {json.dumps(r.get('probe') or {})} "
                     f"unblocking_goal={r['unblocking_goal']} ({r['unblocking_goal_status']})")
    for r in rs["no_component"]:
        lines.append(f"NO COMPONENT {r['blocker_id']}: unblocking_goal={r['unblocking_goal']} "
                     f"({r['unblocking_goal_status']}) hours_to_expiry={r['hours_to_expiry']}")
    for r in rs["no_probe_waiting"]:
        lines.append(f"NO PROBE {r['blocker_id']}: component={r['component']} "
                     f"hours_to_expiry={r['hours_to_expiry']}")
    for r in rs["no_id"]:
        lines.append(f"NO ID (left open, give it a blocker_id): {r['reason']}")
    return "\n".join(lines) + "\n"


def render(res, age_hours):
    if age_hours is None:
        return "▸ blocker escalation: proactive_escalation.blocker_age_hours unset — lane off\n"
    lines = [f"▸ blocker escalation: due={len(res['due'])} cooling={len(res['cooling'])} "
             f"young={len(res['young'])} unaged={len(res['unaged'])}"]
    for u in res["unaged"]:
        lines.append(f"UNAGED (no parseable detected_at/created_at): {u}")
    for d in res["due"]:
        lines += ["", f"DUE {d['blocker_id']}", f"subject: {d['subject']}", "message: |"]
        lines += ["    " + ln for ln in d["message"].rstrip("\n").split("\n")]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--record", metavar="BLOCKER_ID")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--resolve", action="store_true",
                    help="run Phase 0.5b's resolution pass first (read-only without --apply)")
    ap.add_argument("--apply", action="store_true",
                    help="with --resolve: probe, write the slot once, write the phase markers")
    ap.add_argument("--blockers-json", help=argparse.SUPPRESS)  # tests: slots from files
    ap.add_argument("--log-json", help=argparse.SUPPRESS)
    ap.add_argument("--goals-json", help=argparse.SUPPRESS)     # tests: {goal_id: status}
    ap.add_argument("--age-hours", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--re-hours", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--expiry-hours", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--now", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    now = parse_ts(a.now) if a.now else dt.datetime.now().replace(microsecond=0)
    if now is None:
        ap.error("--now is not an ISO timestamp")
    if a.record and a.resolve:
        ap.error("--record and --resolve are separate calls")
    if a.apply and not a.resolve:
        ap.error("--apply needs --resolve")
    if a.resolve:
        return _main_resolve(a, now)
    if a.record:
        ok, payload, err = record(a.record, now)
        print(json.dumps({"recorded": ok, "entry": json.loads(payload), "error": err or None})
              if a.json else (f"recorded {payload}" if ok else f"wm-append.sh failed: {err}"))
        return 0 if ok else 1
    cfg_age, cfg_re = load_config()
    age_hours = a.age_hours if a.age_hours is not None else cfg_age
    re_hours = a.re_hours if a.re_hours is not None else cfg_re
    try:
        blockers = (json.loads(Path(a.blockers_json).read_text()) if a.blockers_json
                    else read_slot("known_blockers"))
        log = (json.loads(Path(a.log_json).read_text()) if a.log_json else read_slot(LOG_SLOT))
    except (SlotError, ValueError, OSError) as exc:
        print(f"blocker-escalation-due: {exc}", file=sys.stderr)
        return 1
    res = due_escalations(blockers, log, age_hours, re_hours, now)
    if a.json:
        print(json.dumps(dict(res, blocker_age_hours=age_hours, re_escalation_hours=re_hours)))
    else:
        sys.stdout.write(render(res, age_hours))
    return 0


def _main_resolve(a, now):
    cfg_age, cfg_re = load_config()
    age_hours = a.age_hours if a.age_hours is not None else cfg_age
    re_hours = a.re_hours if a.re_hours is not None else cfg_re
    expiry = a.expiry_hours if a.expiry_hours is not None else load_no_probe_expiry()
    markers = {"start": phase_marker("phase-start")} if a.apply else {}

    def fail(msg, rs=None):
        print(f"blocker-escalation-due: {msg}", file=sys.stderr)
        if a.apply:
            markers["end"] = phase_marker("phase-end", f"0.5b FAILED: {msg}"[:200])
        if rs is not None:
            print(json.dumps({"resolve": rs, "markers": markers}) if a.json else render_resolve(rs))
        return 1

    try:
        blockers = (json.loads(Path(a.blockers_json).read_text()) if a.blockers_json
                    else read_slot("known_blockers"))
        log = (json.loads(Path(a.log_json).read_text()) if a.log_json else read_slot(LOG_SLOT))
        if not isinstance(blockers, list):
            raise ValueError("known_blockers is not a list")
        ugs = sorted({b.get("unblocking_goal") for b in blockers
                      if isinstance(b, dict) and b.get("resolution") is None
                      and isinstance(b.get("unblocking_goal"), str) and b.get("unblocking_goal")})
        store_error = None
        if a.goals_json:
            statuses = json.loads(Path(a.goals_json).read_text())
        else:
            try:
                statuses = read_goal_statuses(ugs) if ugs else {}
            except StoreError as exc:
                store_error = str(exc)
    except (SlotError, ValueError, OSError) as exc:
        return fail(f"{exc} (nothing resolved, nothing written)")

    if store_error:
        # Which blockers their goals cleared is unknown, so none is resolved; the ageing below runs.
        print(f"blocker-escalation-due: {store_error} (nothing resolved, nothing written)",
              file=sys.stderr)
        rs = empty_resolution()
    else:
        rs = resolve_blockers(blockers, statuses, run_probe if a.apply else None, expiry, now)
    rs.update(applied=a.apply, written=None, no_probe_expiry_hours=expiry, error=store_error)
    if a.apply and rs["resolved"]:
        try:
            ok, n, err = apply_resolutions(rs["resolved"])
        except SlotError as exc:
            ok, n, err = False, 0, str(exc)
        rs["written"] = n if ok else False
        if not ok:
            return fail(f"known_blockers write failed ({err}); the resolutions above did not "
                        "land and the blockers stay open", rs)

    done = {r["blocker_id"]: r["resolution"] for r in rs["resolved"]}
    remaining = [dict(b, resolution=done[b.get("blocker_id") or b.get("id")])
                 if isinstance(b, dict) and (b.get("blocker_id") or b.get("id")) in done
                 and b.get("resolution") is None else b for b in blockers]
    res = due_escalations(remaining, log, age_hours, re_hours, now)
    phase_end = None
    if a.apply:
        if res["due"] or any(r.get("status") == "provisionable" for r in rs["needs_probe"]):
            phase_end = "pending"
        else:
            markers["end"] = phase_marker(
                "phase-end", f"0.5b FAILED: {store_error}"[:200] if store_error else
                f"0.5b resolved={len(rs['resolved'])} "
                f"needs_probe={len(rs['needs_probe'])} no_component={len(rs['no_component'])} "
                f"due={len(res['due'])}")
            phase_end = "written" if markers["end"] else "pending"  # caller retries it
    if a.json:
        print(json.dumps(dict(res, resolve=rs, blocker_age_hours=age_hours,
                              re_escalation_hours=re_hours, markers=markers,
                              phase_end=phase_end)))
    else:
        sys.stdout.write(render_resolve(rs) + render(res, age_hours)
                         + (f"phase_end: {phase_end}\n" if phase_end else ""))
    return 1 if store_error else 0


if __name__ == "__main__":
    sys.exit(main())
