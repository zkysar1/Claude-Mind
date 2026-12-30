#!/usr/bin/env python3
"""sprint-facts — the facts /sprint-planning gathers by hand, on one sheet.

Item 62 of the research hub's LLM-call inventory. /sprint-planning Phases 1-3
have the model run a dozen reads and do arithmetic over them before any of its
real judgment starts: the Phase 1 snapshot counts, the flow ledger line, each
live agent's selector top picks, L2's routing mismatches (with the
intended_agent key's presence count, rb-5542), L4's cadence-fiction and stale
ratios (the guard-4732 formula, from the goal record), L6's zombie candidates
and L7's tier counts. This script does those reads and sums. The model keeps
every judgment: duplicates, priorities, routed-back work, directive verdicts,
and the verified apply.

Reads only. Each source that cannot be read prints NOT READ with the reason,
never a zero (guard-963), so a reader can tell "none" from "unknown". So does a
read the shared budget below no longer covers, and so does every count, list
length or ratio drawn from a read that did not happen: in full when none of its
reads happened, or "NOT READ in full" beside what the reads that did happen show.

Usage: sprint-facts.sh [--top N] [--json]
       sprint-facts.py --selftest
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _proc_tree import run_with_tree_kill  # noqa: E402  (Windows: a Job Object ends the read's tree)
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

try:
    from aspirations import TERMINAL_GOAL_STATUSES  # the single source of truth
except Exception:  # noqa: BLE001 — keep the sheet usable if the import breaks
    TERMINAL_GOAL_STATUSES = {"completed", "skipped", "expired", "decomposed",
                              "superseded"}

# L2: 'either' is the widened routing value; anything else must be a live agent.
ROUTING_WIDE = {"either"}
ZOMBIE_RATIO = 0.8
TIMEOUT_S = 120
# A read-only selector probe has measured 204-261 s on a loaded box, so the probes get longer and run side
# by side: one at a time, a five-agent roster would outlast the Bash tool's 600 s cap (the skill sets the
# Bash timeout to 600000 for this call). The other reads run one at a time and share OTHERS_BUDGET_S,
# kept by the clock, kills included: the world queue read gets at most WORLD_READ_CAP_S of it and each
# other read at most OTHER_READ_CAP_S, so one hung read cannot starve the reads after it (alpha, PR 833
# note 2). A timed-out read runs at most one bounded reap past its limit, so the probes and the last other
# read add one each: 480 + 80 + 2 x 5 stays under the cap.
SELECTOR_TIMEOUT_S = 480
OTHERS_BUDGET_S = 80
OTHER_READ_CAP_S = 30
# The world queue read (aspirations-read.sh --active) took 20.8 to 33.9 s in 12 timed runs on a Windows
# box, so it gets more room; about 30 s of the budget is still left for the reads after it (alpha, PR 833).
WORLD_READ_CAP_S = 50
# After a timeout's kill, the longest wait for the read's pipes. On Windows that wait is _proc_tree's
# _REAP_GRACE_S (5 s; the taskkill path this replaced could wait 5 + 5, alpha's PR 833 note 4).
REAP_S = 5


# ── pure helpers ───────────────────────────────────────────────────────────

def _ts(raw):
    """A naive-UTC datetime from an ISO stamp, or None."""
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return datetime.fromisoformat(raw.strip().replace("Z", "")[:19])
    except ValueError:
        return None


def _goals(asps):
    for a in asps or []:
        for g in a.get("goals") or []:
            if isinstance(g, dict):
                yield a, g


def _open(g):
    return g.get("status") not in TERMINAL_GOAL_STATUSES


def snapshot_counts(asps, now):
    """Phase 1 step 3's counts over the given aspirations."""
    c = {"active_aspirations": len(asps or []), "non_terminal_goals": 0,
         "candidates": 0, "blocked": 0, "user_routed": 0,
         "recurring_open": 0, "recurring_overdue": 0}
    for _, g in _goals(asps):
        if not _open(g):
            continue
        c["non_terminal_goals"] += 1
        st = g.get("status")
        if st == "candidate":
            c["candidates"] += 1
        if st == "blocked":
            c["blocked"] += 1
        if "user" in (g.get("participants") or []):
            c["user_routed"] += 1
        if g.get("recurring"):
            c["recurring_open"] += 1
            last, iv = _ts(g.get("lastAchievedAt")), g.get("interval_hours")
            if (last and isinstance(iv, (int, float)) and iv > 0
                    and (now - last).total_seconds() / 3600.0 > iv):
                c["recurring_overdue"] += 1
    return c


def recurring_ratios(asps, now):
    """L4's evidence, from the goal record (guard-4732, guard-5039): average
    achieved gap = (lastAchievedAt - created_at) / achievedCount hours;
    fiction = that gap / interval_hours; stale = hours since lastAchievedAt /
    that gap. Goals that never achieved, or lack a field, are listed with the
    missing field named instead of a ratio."""
    rows = []
    for _, g in _goals(asps):
        if not g.get("recurring") or not _open(g):
            continue
        gid, iv = g.get("id"), g.get("interval_hours")
        last = _ts(g.get("lastAchievedAt"))
        born = _ts(g.get("created_at") or g.get("created"))
        n = g.get("achievedCount")
        missing = [k for k, ok in (("interval_hours", isinstance(iv, (int, float)) and iv > 0),
                                   ("lastAchievedAt", last is not None),
                                   ("created_at", born is not None),
                                   ("achievedCount", isinstance(n, int) and n > 0)) if not ok]
        if missing:
            rows.append({"id": gid, "missing": missing})
            continue
        gap = (last - born).total_seconds() / 3600.0 / n
        if gap <= 0:
            rows.append({"id": gid, "missing": ["a positive achieved gap"]})
            continue
        since = (now - last).total_seconds() / 3600.0
        rows.append({"id": gid, "interval_hours": iv, "avg_gap_h": round(gap, 1),
                     "fiction": round(gap / iv, 2), "stale": round(since / gap, 2),
                     "intended_agent": g.get("intended_agent")})
    return sorted(rows, key=lambda r: (-r.get("stale", -1), str(r["id"])))


def zombie_candidates(asps):
    """L6: completion >= 0.8 with every open goal blocked or deferred."""
    out = []
    for a in asps or []:
        gs = [g for g in a.get("goals") or [] if isinstance(g, dict)]
        if not gs:
            continue
        done = sum(1 for g in gs if g.get("status") == "completed")
        rest = [g for g in gs if _open(g)]
        if not rest or done / len(gs) < ZOMBIE_RATIO:
            continue
        if all(g.get("status") == "blocked" or g.get("defer_reason") for g in rest):
            out.append({"id": a.get("id"), "title": (a.get("title") or "")[:80],
                        "completed": done, "goals": len(gs),
                        "remaining": [g.get("id") for g in rest]})
    return out


def routing_mismatches(rows_by_agent, roster):
    """L2 over the per-agent selector rows (never the compact, rb-5542): rows
    whose intended_agent is set but names neither a live agent nor 'either',
    with how many rows carry the key at all."""
    live = set(roster)
    seen, present, total, bad = set(), 0, 0, {}
    for rows in rows_by_agent.values():
        for r in rows or []:
            gid = r.get("goal_id")
            if gid in seen:
                continue
            seen.add(gid)
            total += 1
            ia = r.get("intended_agent")
            if ia is None:
                continue
            present += 1
            if ia not in live and ia not in ROUTING_WIDE:
                bad.setdefault(str(ia), []).append(gid)
    return {"rows": total, "intended_agent_present": present,
            "mismatches": {k: sorted(v) for k, v in sorted(bad.items())}}


def top_picks(rows, n):
    return [{"goal_id": r.get("goal_id"), "score": r.get("score"),
             "title": (r.get("title") or "")[:70]} for r in (rows or [])[:n]]


# ── reads ──────────────────────────────────────────────────────────────────

def _proc_table():
    """{pid: (ppid, pgid)} from /proc, or {} where there is none."""
    table = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return table
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % name, encoding="utf-8", errors="replace") as fh:
                stat = fh.read()
            fields = stat[stat.rindex(")") + 2:].split()   # the command name may hold spaces
            table[int(name)] = (int(fields[1]), int(fields[2]))
        except (OSError, ValueError, IndexError):
            continue                                          # gone, or not readable
    return table


def _linked_group(root, table=None):
    """The pids in root's process group that root reaches by parent links, root included.

    A daemon a read spawns and disowns (rt_spawn in _runtime.sh: `cmd & disown` in a
    subshell that then exits) stays in the read's group but has left those links: its
    parent is init or a subreaper. It is shared, so it is not in this set."""
    table = _proc_table() if table is None else table
    kids = {}
    for pid, (ppid, pgid) in table.items():
        if pgid == root:
            kids.setdefault(ppid, []).append(pid)
    found, todo = set(), [root]
    while todo:
        pid = todo.pop()
        if pid not in found:
            found.add(pid)
            todo.extend(kids.get(pid, ()))
    return found


def _signal(pid, sig):
    if pid > 1 and pid != os.getpid():
        try:
            os.kill(pid, sig)
        except OSError:
            pass                                              # gone, or not ours


def _end_tree(p):
    """POSIX: kill a timed-out read and what it still runs, then reap it, bounded.

    The read runs in its own process group. Killing the whole group (killpg) also
    killed the shared mind_api daemon when the read had spawned it (alpha, PR 833
    note 3), so only the part of the group linked to the read by parent links dies
    (_linked_group). Each pass stops what it finds, so nothing forks past the last
    pass, then all of it is killed. With no /proc only the read itself is killed;
    the bounded reap below still returns."""
    stopped = set()
    for _ in range(8):
        new = _linked_group(p.pid) - stopped
        if not new:
            break
        for pid in new:
            _signal(pid, signal.SIGSTOP)
        stopped |= new
    for pid in stopped:
        _signal(pid, signal.SIGKILL)
    try:
        p.kill()
    except OSError:
        pass
    try:
        p.communicate(timeout=REAP_S)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass  # a process outside the tree still holds a pipe: give its output up


def _run(argv, agent=None, timeout=TIMEOUT_S):
    """(stdout, None) or (None, reason). Never raises. A timeout ends the read's children too.

    POSIX: the read runs in its own process group and _end_tree kills what of it is still
    linked to the read. Windows: taskkill /T lost the link at the bash shim that `python3`
    is there (_paths.sh), so the python behind a read ran on past its limit (alpha, PR 833
    note 1); _proc_tree holds the read in a Job Object and ends all of it. A daemon the read
    spawned is in that job too and ends with it: the Windows twin of note 3, not yet spared."""
    env = dict(os.environ)
    if agent:
        env["MIND_AGENT"] = agent
        env["MIND_AGENT"] = agent
    text = dict(text=True, env=env, encoding="utf-8", errors="replace")
    try:
        if hasattr(os, "killpg"):
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 start_new_session=True, **text)
            try:
                out, err = p.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                _end_tree(p)
                raise
            rc = p.returncode
        else:
            r = run_with_tree_kill(subprocess.run, argv, capture_output=True, timeout=timeout, **text)
            out, err, rc = r.stdout, r.stderr, r.returncode
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"{e.__class__.__name__}: {str(e)[:120]}"
    if rc != 0:
        return None, f"exit {rc}: {(err or out or '').strip()[:160]}"
    return out, None


def _json(argv, agent=None, timeout=TIMEOUT_S):
    out, err = _run(argv, agent, timeout)
    if err:
        return None, err
    try:
        return json.loads(out), None
    except ValueError as e:
        return None, f"not JSON ({e})"


def _sh(name, *args):
    return bash_cmd(HERE / name, *args)


def gather(top, clock=time.monotonic):
    facts, notread = {}, {}
    spent = [0.0]

    def other(fn, argv, agent=None, cap=OTHER_READ_CAP_S):
        """fn(argv, agent, timeout) within ``cap`` and what is left of OTHERS_BUDGET_S."""
        left = OTHERS_BUDGET_S - spent[0]
        if left < 1:
            return None, f"not run: the {OTHERS_BUDGET_S} s shared by the reads other than the selector was spent"
        start = clock()
        try:
            return fn(argv, agent, min(cap, left))
        finally:
            spent[0] += clock() - start

    ts, err = other(_json, _sh("team-state-read.sh", "--json"))
    roster = sorted((ts or {}).get("agent_status", {}) or {}) if not err else []
    if err or not roster:
        notread["roster"] = err or "agent_status is empty"
    facts["roster"] = roster

    # The aspiration reads the counts, the recurring list and the zombie list are drawn
    # from: which ones were read, and which were not.
    asp_read, asp_missing = [], []
    world, err = other(_json, _sh("aspirations-read.sh", "--active"), cap=WORLD_READ_CAP_S)
    if err:
        notread["world aspirations"] = err
        asp_missing.append("world aspirations")
    else:
        asp_read.append("world")
    asps = list(world or [])
    if "roster" in notread:
        asp_missing.append("the agents' queues (roster NOT READ)")
    for a in roster:
        mine, err = other(_json, _sh("aspirations-read.sh", "--active", "--source", "agent"), a)
        if err:
            notread[f"{a} aspirations"] = err
            asp_missing.append(f"{a} aspirations")
        else:
            asp_read.append(a)
            asps += list(mine or [])

    rows_by_agent = {}
    # --probe: a plain select writes the probed agent's selector state even
    # for a resident partner; --probe does not ().
    with ThreadPoolExecutor(max_workers=max(1, len(roster))) as pool:
        probes = {a: pool.submit(_json, _sh("goal-selector.sh", "select", "--probe"), a, SELECTOR_TIMEOUT_S)
                  for a in roster}
    sel_missing = ["every selector (roster NOT READ)"] if "roster" in notread else []
    for a in roster:
        rows, err = probes[a].result()
        if err or not isinstance(rows, list):
            notread[f"{a} selector"] = err or "not a JSON array"
            sel_missing.append(f"{a} selector")
            continue
        rows_by_agent[a] = rows
    me = os.environ.get("MIND_AGENT") or (roster[0] if roster else None)
    n_scan = len(rows_by_agent.get(me, [])) if me in rows_by_agent else None

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    counts = snapshot_counts(asps, now)
    if not asp_read:                  # none of the reads these are drawn from happened
        counts = dict.fromkeys(counts)
    facts["counts"] = counts
    facts["counts"]["selectable_for_" + str(me)] = n_scan
    if n_scan is not None:
        out, err = other(_run, [sys.executable, str(HERE / "goal-flow-report.py"), "--ledger",
                                "--selector-scan", str(n_scan)])
        facts["flow_ledger"] = out.strip() if out else None
        if err:
            notread["flow ledger"] = err
    else:
        facts["flow_ledger"] = None
        notread["flow ledger"] = "no selector scan for " + str(me)
    facts["top_picks"] = {a: top_picks(r, top) for a, r in rows_by_agent.items()}
    facts["routing"] = routing_mismatches(rows_by_agent, roster) if rows_by_agent else None
    facts["routing_not_read"] = sel_missing
    facts["recurring"] = recurring_ratios(asps, now) if asp_read else None
    facts["zombies"] = zombie_candidates(asps) if asp_read else None
    facts["aspirations_not_read"] = asp_missing
    out, err = other(_run, _sh("groom-tiers.sh"))
    facts["tiers"] = out.strip() if out else None
    if err:
        notread["tier counts"] = err
    facts["not_read"] = notread
    return facts


def _in_part(missing):
    """The lead-in for a line drawn from reads of which some did not happen."""
    return f"NOT READ in full (not read: {', '.join(missing)}); over what was read: " if missing else ""


def render(f, top):
    asp_missing = f.get("aspirations_not_read") or []
    L = ["SPRINT FACTS (sprint-facts.sh; reads only — judgments stay with the model)"]
    L.append("roster: " + (", ".join(f["roster"]) or "NOT READ"))
    L.append("counts: " + _in_part(asp_missing) + ", ".join(
        f"{k} {'NOT READ' if v is None else v}" for k, v in f["counts"].items()))
    L.append("flow ledger (verbatim): " + (f["flow_ledger"] or "NOT READ"))
    for a, picks in f["top_picks"].items():
        L.append(f"top {top} for {a}:")
        L += [f"  {p['score']:>8}  {p['goal_id']}  {p['title']}" for p in picks]
    r = f["routing"]
    if r is None:
        L.append("routing: NOT READ (no selector rows were read)")
    else:
        L.append(f"routing: {_in_part(f.get('routing_not_read'))}{len(r['mismatches'])} unlisted value(s);"
                 f" intended_agent present on {r['intended_agent_present']} of {r['rows']} selector rows")
        L += [f"  {k}: {', '.join(v)}" for k, v in r["mismatches"].items()]
    rec = f["recurring"]
    head = "recurring (guard-4732; fiction = avg gap / interval, stale = since last / avg gap): "
    L.append(head + ("NOT READ" if rec is None else f"{_in_part(asp_missing)}{len(rec)} open"))
    for x in rec or []:
        if "missing" in x:
            L.append(f"  {x['id']}: no ratio, missing {', '.join(x['missing'])}")
        else:
            L.append(f"  {x['id']}: stale {x['stale']}  fiction {x['fiction']}"
                     f"  (avg gap {x['avg_gap_h']}h vs {x['interval_hours']}h)")
    z = f["zombies"]
    head = f"zombie candidates (completion >= {ZOMBIE_RATIO}, rest blocked or deferred): "
    L.append(head + ("NOT READ" if z is None else f"{_in_part(asp_missing)}{len(z)}"))
    L += [f"  {x['id']} {x['completed']}/{x['goals']}  remaining"
          f" {', '.join(map(str, x['remaining']))}  {x['title']}" for x in z or []]
    L.append("tiers (groom-tiers.sh, verbatim):")
    L += ["  " + ln for ln in (f["tiers"] or "NOT READ").splitlines()]
    for k, v in f["not_read"].items():
        L.append(f"NOT READ {k}: {v}")
    return "\n".join(L)


# ── selftest ───────────────────────────────────────────────────────────────

def _selftest():
    now = datetime(2026, 12, 10, 12, 0, 0)
    asps = [
        {"id": "asp-1", "title": "zombie", "goals": [
            {"id": "g-1-1", "status": "completed"}, {"id": "g-1-2", "status": "completed"},
            {"id": "g-1-3", "status": "completed"}, {"id": "g-1-4", "status": "completed"},
            {"id": "g-1-5", "status": "blocked"}]},
        {"id": "asp-2", "title": "live", "goals": [
            {"id": "g-2-1", "status": "pending", "participants": ["agent", "user"]},
            {"id": "g-2-2", "status": "pending", "recurring": True, "interval_hours": 6,
             "created_at": "2026-12-01T12:00:00", "lastAchievedAt": "2026-12-09T12:00:00",
             "achievedCount": 8},
            {"id": "g-2-3", "status": "pending", "recurring": True, "interval_hours": 6},
            {"id": "g-2-4", "status": "candidate"}]},
    ]
    c = snapshot_counts(asps, now)
    assert c == {"active_aspirations": 2, "non_terminal_goals": 5, "candidates": 1,
                 "blocked": 1, "user_routed": 1, "recurring_open": 2,
                 "recurring_overdue": 1}, c
    rec = recurring_ratios(asps, now)
    assert rec[0]["id"] == "g-2-2" and rec[0]["avg_gap_h"] == 24.0, rec
    assert rec[0]["fiction"] == 4.0 and rec[0]["stale"] == 1.0, rec
    assert rec[1] == {"id": "g-2-3", "missing": ["lastAchievedAt", "created_at",
                                                 "achievedCount"]}, rec
    z = zombie_candidates(asps)
    assert [x["id"] for x in z] == ["asp-1"] and z[0]["remaining"] == ["g-1-5"], z
    rows = {"alpha": [{"goal_id": "g-1", "intended_agent": "alpha"},
                      {"goal_id": "g-2", "intended_agent": "any"},
                      {"goal_id": "g-3"}],
            "bravo": [{"goal_id": "g-2", "intended_agent": "any"},
                      {"goal_id": "g-4", "intended_agent": "either"},
                      {"goal_id": "g-5", "intended_agent": "delta"}]}
    r = routing_mismatches(rows, ["alpha", "bravo"])
    assert r == {"rows": 5, "intended_agent_present": 4,
                 "mismatches": {"any": ["g-2"], "delta": ["g-5"]}}, r
    sheet = render({"roster": ["alpha"], "counts": c, "flow_ledger": None,
                    "top_picks": {"alpha": top_picks([{"goal_id": "g-1", "score": 9.5,
                                                       "title": "t"}], 3)},
                    "routing": r, "recurring": rec, "zombies": z, "tiers": None,
                    "not_read": {"flow ledger": "exit 2: x"}}, 3)
    assert "flow ledger (verbatim): NOT READ" in sheet and "NOT READ flow ledger" in sheet
    print("sprint-facts selftest: OK")
    return 0


def main(argv):
    top, as_json = 10, False
    it = iter(argv)
    for a in it:
        if a == "--selftest":
            return _selftest()
        if a == "--json":
            as_json = True
        elif a == "--top":
            top = int(next(it, 10))
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
        else:
            print(f"sprint-facts: unknown argument {a}", file=sys.stderr)
            return 2
    f = gather(top)
    print(json.dumps(f, ensure_ascii=False, indent=1) if as_json else render(f, top))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
