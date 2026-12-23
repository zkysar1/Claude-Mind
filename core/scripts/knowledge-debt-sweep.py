#!/usr/bin/env python3
"""knowledge-debt-sweep -- the mechanical half of the knowledge-debt sweep.

core/config/encoding-protocol-digest.md Section E is the algorithm both lanes
run on the `knowledge_debt` working-memory slot (aspirations-consolidate Step
2.25 and encode-session Lane 1.5). Most of it is bookkeeping the model did by
hand on every sweep:

  step 0  coerce a bare-string entry into an object (g-115-4021);
  step 2  null-key lane: find the first g-NNN-NN in reason / routed_goal /
          source_goal, look the goal up, resolve when it is completed
          (g-115-5150); never on age;
  step 3  the inline-resolution test (priority HIGH or sessions_deferred >= 2)
          and, for everything left open, sessions_deferred += 1;
  step 4  the max-defer ceiling (10): execution-diary line BEFORE removal, and
          a MEDIUM Investigate for a HIGH debt;
  step 5  write-back with the CAS token (g-115-8667), one retry on rc 9 onto a
          fresh read, then a write without the token;
  step 6  collapse non-null node_key duplicates, keeping the oldest row and the
          highest counters; never collapse node_key null.

Step 1 (debt-attribution.sh, the node-update predicate) and step 3's actual
reconciliation stay with the model; it passes the keys of the entries it
resolved to `apply`.

Usage:
    knowledge-debt-sweep.py plan
    knowledge-debt-sweep.py apply [--resolved KEY,...] [--dry-run]

`plan` prints {total, entries:[{key, lane, entry, goal_id, goal_status}]},
sorted HIGH first then oldest. key is a fingerprint of the normalized entry
(stable across a re-read, so a concurrent append does not shift it). lane is:
    attribution    node_key set: run debt-attribution.sh (step 1)
    routed-goal    null-key and its goal is completed: apply resolves it
    inline         priority HIGH or sessions_deferred >= 2: try to reconcile
    carry          none of the above: apply ages it
An entry in attribution or inline that the model does not resolve is carried.

`apply` re-reads the slot, resolves routed-goal entries plus --resolved keys,
ages the rest, drops those reaching the ceiling (diary first; Investigate for
HIGH), dedups, and writes back with the token. It prints {resolved_auto,
resolved_by_model, carried, dropped, written, retried, cas}. --dry-run writes
nothing and prints the same counts plus the list it would write.

Exit 0 on an answer, 2 on a read or write failure (the slot is left as read).
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

CEILING = 10
INLINE_DEFERRED = 2
TIMEOUT = 60
GOAL_RE = re.compile(r"g-\d+-\d+")
PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
COUNTER_SKIP = {"sessions_deferred"}


class SweepError(RuntimeError):
    pass


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd
    try:
        return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                              capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise SweepError(f"{script} timed out after {TIMEOUT}s")


def read_slot():
    p = _run("wm-read.sh", "knowledge_debt", "--json")
    if p.returncode != 0:
        raise SweepError(f"wm-read exit {p.returncode}: {p.stderr.strip()[:200]}")
    raw = p.stdout.strip()
    if raw in ("", "null"):
        return []
    try:
        val = json.loads(raw)
    except ValueError:
        raise SweepError("wm-read printed no JSON")
    if not isinstance(val, list):
        raise SweepError("knowledge_debt is not a list")
    return val


def read_token():
    p = _run("wm-ages.sh", "--json")
    if p.returncode != 0:
        return None
    try:
        return (json.loads(p.stdout) or {}).get("knowledge_debt", {}).get("update_count")
    except (ValueError, AttributeError):
        return None


def write_slot(entries, token):
    args = ["knowledge_debt"]
    if token is not None:
        args += ["--expect-update-count", str(token)]
    return _run("wm-set.sh", *args, stdin=json.dumps(entries)).returncode


def goal_status(goal_id):
    p = _run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    if p.returncode != 0:
        return None
    try:
        rows = json.loads(p.stdout)
    except ValueError:
        return None
    if isinstance(rows, dict):
        rows = rows.get("goals") or rows.get("rows") or []
    statuses = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            s = r.get("status") or r.get("terminal_status")
            if s and s != "superseded":
                statuses.append(s)
    if "completed" in statuses:
        return "completed"
    return statuses[0] if statuses else None


# ---- pure parts -------------------------------------------------------------

def normalize(entry):
    """Step 0: a bare string becomes an object; created stays null."""
    if isinstance(entry, str):
        return {"node_key": None, "reason": entry, "priority": "medium",
                "created": None, "sessions_deferred": 0}
    return dict(entry) if isinstance(entry, dict) else None


def fingerprint(entry):
    return hashlib.sha256(json.dumps(entry, sort_keys=True, default=str)
                          .encode("utf-8")).hexdigest()[:12]


def _created(e):
    return str(e.get("created") or e.get("_item_ts") or "")


def _deferred(e):
    try:
        return int(e.get("sessions_deferred") or 0)
    except (TypeError, ValueError):
        return 0


def sort_key(e):
    pr = PRIORITY_RANK.get(str(e.get("priority") or "").upper(), 1)
    created = _created(e)
    return (pr, created == "", created)


def goal_ref(e):
    for field in ("reason", "routed_goal", "source_goal"):
        m = GOAL_RE.search(str(e.get(field) or ""))
        if m:
            return m.group(0)
    return None


def lane(e, status_of):
    """(lane, goal_id, goal_status) for one normalized entry."""
    if e.get("node_key"):
        return "attribution", None, None
    gid = goal_ref(e)
    st = status_of(gid) if gid else None
    if st == "completed":
        return "routed-goal", gid, st
    if str(e.get("priority") or "").upper() == "HIGH" or _deferred(e) >= INLINE_DEFERRED:
        return "inline", gid, st
    return "carry", gid, st


def plan(raw, status_of):
    rows = [e for e in (normalize(x) for x in raw) if e is not None]
    rows.sort(key=sort_key)
    out = []
    for e in rows:
        ln, gid, st = lane(e, status_of)
        out.append({"key": fingerprint(e), "lane": ln, "entry": e,
                    "goal_id": gid, "goal_status": st})
    return {"total": len(out), "entries": out}


def dedup(entries):
    """Step 6: one row per non-null node_key; oldest kept, counters maxed."""
    out, by_key = [], {}
    for e in entries:
        nk = e.get("node_key")
        if not nk:
            out.append(e)
            continue
        if nk not in by_key:
            by_key[nk] = e
            out.append(e)
            continue
        keep = by_key[nk]
        older, newer = (keep, e) if (_created(keep) or "~") <= (_created(e) or "~") else (e, keep)
        merged = dict(older)
        for k, v in newer.items():
            if k in COUNTER_SKIP:
                continue
            if isinstance(v, (int, float)) and not isinstance(v, bool) \
                    and isinstance(merged.get(k), (int, float)) and v > merged[k]:
                merged[k] = v
        merged["sessions_deferred"] = max(_deferred(keep), _deferred(e))
        out[out.index(keep)] = merged
        by_key[nk] = merged
    return out


def decide(raw, resolved_keys, status_of):
    """Resolve, age and drop. Returns (keep, report, drops)."""
    p = plan(raw, status_of)
    keep, drops = [], []
    rep = {"resolved_auto": 0, "resolved_by_model": 0, "carried": 0, "dropped": 0}
    for row in p["entries"]:
        e = row["entry"]
        if row["lane"] == "routed-goal":
            rep["resolved_auto"] += 1
            continue
        if row["key"] in resolved_keys:
            rep["resolved_by_model"] += 1
            continue
        e = dict(e)
        e["sessions_deferred"] = _deferred(e) + 1
        if e["sessions_deferred"] >= CEILING:
            rep["dropped"] += 1
            drops.append((row["key"], e))
            continue
        rep["carried"] += 1
        keep.append(e)
    return dedup(keep), rep, drops


def _filing_target():
    """(aspiration id, --source value) of this deployment's maintenance home."""
    try:
        from _escalation_target import resolve, source_flag
        from _paths import AGENT_DIR, CORE_ROOT, WORLD_DIR
        asp, _via = resolve(CORE_ROOT, WORLD_DIR, AGENT_DIR)
        return asp, source_flag(asp, WORLD_DIR, AGENT_DIR)
    except Exception:  # noqa: BLE001
        return "asp-115", "world"  # fallback: the upstream default, so the add fails loudly


def record_drop(e):
    nk = e.get("node_key") or "null"
    line = (f"KNOWLEDGE DEBT DROPPED (ceiling {e['sessions_deferred']}): node_key={nk} "
            f"priority={e.get('priority')} source_goal={e.get('source_goal')} — {e.get('reason')}")
    p = _run("execution-diary.sh", "append",
             stdin=json.dumps({"entry_type": "observation", "content": line}))
    if p.returncode != 0:
        raise SweepError(f"execution-diary append exit {p.returncode}; nothing removed")
    if str(e.get("priority") or "").upper() == "HIGH":
        goal = {"title": "Investigate: HIGH knowledge debt hit the max-defer ceiling",
                "description": (f"Dropped at sessions_deferred={e['sessions_deferred']}. node_key={nk}. "
                                f"source_goal={e.get('source_goal')}. Verbatim reason, preserved because "
                                f"the entry is being discarded: {e.get('reason')}"),
                "priority": "MEDIUM", "participants": ["agent"], "category": "framework-maintenance",
                "tags": ["knowledge-debt", "max-defer-drop"],
                "origin_signal": "investigate:knowledge-debt-ceiling"}
        asp, source = _filing_target()
        p = _run("aspirations-add-goal.sh", "--source", source, asp, stdin=json.dumps(goal))
        if p.returncode != 0:
            print(f"knowledge-debt-sweep: the Investigate goal for node_key={nk} was not filed "
                  f"({asp}, {source}, exit {p.returncode}: {(p.stderr or '').strip()[:160]}); "
                  f"the diary line holds the debt", file=sys.stderr)


def apply(resolved_keys, dry_run=False):
    token = read_token()
    raw = read_slot()
    keep, rep, drops = decide(raw, resolved_keys, goal_status)
    rep.update(written=False, retried=False, cas=token is not None)
    if dry_run:
        rep["would_write"] = keep
        return rep
    for _key, e in drops:
        record_drop(e)
    rc = write_slot(keep, token)
    if rc == 9:
        rep["retried"] = True
        token = read_token()
        # a dropped entry already has its diary line: treat it as gone on the re-read
        keep, _rep, _drops = decide(read_slot(), resolved_keys | {k for k, _e in drops}, goal_status)
        rc = write_slot(keep, token)
        if rc == 9:
            rep["cas"] = False
            rc = write_slot(keep, None)
    if rc != 0:
        raise SweepError(f"wm-set exit {rc}")
    rep["written"] = True
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    a = sub.add_parser("apply")
    a.add_argument("--resolved", default="")
    a.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "plan":
            out = plan(read_slot(), goal_status)
        else:
            keys = {k.strip() for k in args.resolved.split(",") if k.strip()}
            out = apply(keys, args.dry_run)
    except SweepError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
