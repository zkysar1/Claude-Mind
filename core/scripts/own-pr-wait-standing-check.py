#!/usr/bin/env python3
"""own-pr-wait-standing-check — read-side detective for own-PR waits ().

WHY THIS EXISTS. The write-time gate (core/scripts/gates/defer_self_artifact.py,
g-353-109 / g-370-12187) refuses a stored wait whose clearing event is the goal's
OWN pull request landing — the deadlock shape where the selector withholds a goal
whose stored wait is unmet, so no Body can claim it when the merge turn opens.
That gate FAILS OPEN (guard-142): when the code host is unreadable at write time,
_pr_facts returns {} and the gate allows. So a wait that the gate would refuse
TODAY can still sit in the store, and nothing re-runs the gate over waits already
stored. Measured 2026-12-16 (g-374-17207): pc-g17207-pr1474-merged sat ~8.8 h
behind PR 1474, the goal's own pull request, cleared by hand.

WHAT IT PRINTS. For every non-terminal goal whose stored verification.preconditions
entry is a wait landing_prs() recognises (a pr_merged / pr_ready wait, or a
command_succeeds that is one merge probe), resolve the PR's head branch the way
goal-precondition-set.py's _pr_facts does and run evaluate_precondition. Print
each goal the gate would refuse TODAY, with the census denominator (goals with a
recognised PR wait) and an UNMEASURED count (a wait whose code-host facts could
not be read — the gate's fail-open blind spot, never read as clean).

SECOND SIGNAL. A PR such a wait names that is absent from dev-sequencer-order.py's
order, or present with has_ready false, past a window derived from a measured
own-PR wait age. The window is derived here from the live store: the oldest
flagged own-PR wait's age, floored at a minimum so a fresh wait is not flagged.

AN UNREADABLE CODE HOST MUST READ UNMEASURED, NEVER CLEAN (guard-142 / the
goal's outcome 2). A wait whose PR facts cannot be read is counted UNMEASURED and
printed as such; it is never folded into the clean set.

READ-ONLY: it never clears, never writes a defer, never touches the queue. The
clear is a seat's job once the flag is read. Exit codes: 0 always (a listing is a
report, not a gate) — the monitor-tick probe contract (core/config/monitor-probes.yaml)
reads rc, so this stays 0 and posts its own board notice when it flags.

Wired into the named standing consumer: monitor-tick.py (core/config/monitor-probes.yaml,
runs from iteration-close.sh productivity-check each cycle). g-378-18621's
list-hidden-waits consumer does not exist yet, so monitor-tick is the pick.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _rt  # canonical Python -> daemon client (post-cutover)

# The gate's own vocabulary — the one source of truth for "what is a PR wait".
from gates.defer_self_artifact import evaluate_precondition, landing_prs  # noqa: E402

# goal-precondition-set's _pr_facts is the head-branch resolver; import it so the
# detective and the write gate cannot disagree about what a PR's head is.
try:
    from goal_precondition_set import _pr_facts as _resolve_pr_facts  # noqa: E402
except Exception:  # the module name has a hyphen; fall back to a local resolver
    _resolve_pr_facts = None

# A free-form defer that names a PR this goal must land: "PR #502 ... awaits ... TURN"
# or "PR #1479 ... must be opened". The progress_note of 2026-12-17 measured two
# such shapes; a check keyed on stored waits alone lists neither.
_FREEFORM_PR_RE = re.compile(r"PR\s*#?(\d{2,5})\b")
_AWAITS_RE = re.compile(r"awaits?\b|\bTURN\b|must be opened|waiting for\b", re.I)

# A wait age floor: a wait younger than this is not yet a stuck own-PR wait.
_MIN_WINDOW_HOURS = 6.0


def _read_goals(source):
    """Read all active goals from one queue source via the daemon. Mirrors
    list-hidden-waits._read_goals: RtError is FATAL (guard-383)."""
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        print(f"[own-pr-wait-check] {source} read failed: {e.body or e}", file=sys.stderr)
        sys.exit(1)
    data = json.loads(out) if isinstance(out, str) else out
    goals = []
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            goals.append(g)
    return goals


def _non_terminal(goals):
    """Goals whose status is not terminal. Terminal statuses per CLAUDE.md:
    completed, skipped, expired, decomposed, superseded, archived, resolved."""
    terminal = {"completed", "skipped", "expired", "decomposed", "superseded",
                "archived", "resolved"}
    return [g for g in goals if str(g.get("status") or "").lower() not in terminal]


def _pr_wait_entries(g):
    """The goal's stored verification.preconditions entries that landing_prs
    recognises as a wait on a PR landing."""
    pcs = (g.get("verification") or {}).get("preconditions") or []
    return [p for p in pcs if isinstance(p, dict) and landing_prs(p)]


def _freeform_pr_waits(g):
    """PR numbers named in a free-form defer_reason that awaits a TURN / landing.
    Returns {pr_number: clause_text}. The 2026-12-17 note measured two such shapes
    (g-374-17290, g-374-17346); a stored-wait-only check lists neither."""
    defer = str(g.get("defer_reason") or "")
    if not defer:
        return {}
    found = {}
    for m in _FREEFORM_PR_RE.finditer(defer):
        n = m.group(1)
        # The clause around the PR mention: from the match to the next sentence end.
        clause = defer[m.start():m.start() + 200]
        clause = clause.split(". ")[0]
        if _AWAITS_RE.search(clause):
            found[n] = clause.strip()[:200]
    return found


def _resolve_repo(entry, g):
    """The repo a PR wait names: entry.repo, else a --repo flag in its command,
    else the goal's description. Mirrors _pr_facts' repo resolution."""
    repo = entry.get("repo")
    if isinstance(repo, str) and repo.strip():
        return repo.strip()
    m = re.search(r"--repo[\s=]+([\w.-]+/[\w.-]+)", str(entry.get("command") or ""))
    if m:
        return m.group(1)
    # Fall back to the goal's own words (a repo named in the description).
    desc = str(g.get("description") or "")
    m = re.search(r"([\w.-]+/[\w.-]+)\s+PR\s*#?\d+", desc)
    if m:
        return m.group(1)
    return None


def _gh_pr_facts(pr_numbers, repo):
    """{pr: {headRefName, title}} from the code host, or {} for any it cannot read.
    The same call _pr_facts makes; a failed read is {} (fail-open, guard-142)."""
    facts = {}
    if not repo:
        return facts
    for n in pr_numbers:
        try:
            res = subprocess.run(
                ["gh", "pr", "view", n, "--repo", repo, "--json", "headRefName,title"],
                capture_output=True, text=True, timeout=20)
            if res.returncode == 0:
                got = json.loads(res.stdout)
                if isinstance(got, dict):
                    facts[n] = got
        except Exception:
            pass
    return facts


def _world_script(name):
    """Resolve a world script path the way _paths.sh does: WORLD_PATH/MIND_WORLD env
    first, then agents/alpha/local-paths.conf WORLD_PATH, then the repo-local
    .mind-data/world default. Returns None when the world is unreachable (the caller
    counts that UNMEASURED, never clean)."""
    import os
    candidates = []
    env_w = os.environ.get("WORLD_PATH") or os.environ.get("MIND_WORLD")
    if env_w:
        candidates.append(Path(env_w))
    lp = SCRIPT_DIR.parent.parent / "agents" / "alpha" / "local-paths.conf"
    if lp.exists():
        try:
            for line in lp.read_text().splitlines():
                if line.startswith("WORLD_PATH="):
                    candidates.append(Path(line.split("=", 1)[1].strip()))
        except Exception:
            pass
    candidates.append(SCRIPT_DIR.parent.parent / ".mind-data" / "world")
    for base in candidates:
        p = base / "scripts" / name
        if p.exists():
            return p
    return None


def _sequencer_pr_states():
    """{pr_number: {has_ready, in_order}} from dev-sequencer-order.py's order, or
    {} when the order cannot be read (UNMEASURED, never clean). Runs the world
    script with --read-pr-states so the UNANNOUNCED block is present (the
    measurement hazard the 2026-12-20 note recorded: without the flag a PR reads
    as absent)."""
    states = {}
    try:
        world_script = _world_script("dev-sequencer-order.py")
        if world_script is None:
            return states
        # --read-pr-states OWNER reads GitHub for the PRs the board posts name, so a
        # merged PR is dropped and a draft is flagged (the report's own contract). The
        # order lives per PLANE, not at the top level: planes[].order[] carries each PR
        # with has_ready. The top-level order is the seat-listing order and is empty
        # whenever no seat is listing (the norm), so parsing only the top level found
        # nothing — measured 2026-12-27: order=[] yet 8 planes with 4-5 rows each.
        # OWNER is the code-host account the fleet posts under (guard: the account is
        # the fleet's, not a repo owner guess); report rc!=0 is UNMEASURED, never clean.
        res = subprocess.run(
            [sys.executable, str(world_script), "report", "--read-pr-states",
             "<CODE_HOST_ACCOUNT>", "--json"],
            capture_output=True, text=True, timeout=180)
        if res.returncode != 0:
            return states
        report = json.loads(res.stdout)
        for plane in report.get("planes") or []:
            for row in plane.get("order") or []:
                n = str(row.get("pr"))
                if n:
                    states[n] = {"in_order": True,
                                 "has_ready": bool(row.get("has_ready"))}
        # A PR dropped by state (merged/closed) is not in the order and has no READY:
        # the plane's dropped_by_state lists it, so read it there too — a named PR that
        # was merged is the clearest own-PR-wait-stuck case, and it is NOT in order.
        for plane in report.get("planes") or []:
            for row in plane.get("dropped_by_state") or []:
                n = str(row.get("pr") or "")
                if n:
                    states.setdefault(n, {"in_order": False, "has_ready": False,
                                          "dropped": True})
    except Exception:
        pass
    return states


def _selftest():
    """Offline positive control ( OUTCOME 3): three synthetic waits,
    no queue or code-host reads, using goal ids that are synthetic by construction
    (g-900-900 / g-901-901 / g-902-902 — never live queue entries). C1: a wait on
    a PR whose head branch carries the goal's own id must be REFUSED (lane 3).
    C2: the same PR waited on by another goal must be ALLOWED. C3: an unreadable
    code host (pr_facts={}) must fail open as UNMEASURED, never refuse."""
    cases = []
    wait = {"id": "pc-selftest-pr777-merged", "type": "pr_merged", "pr": 777,
            "repo": "synthetic/selftest-repo"}
    facts = {"777": {"headRefName": "alpha/g-900-900-selftest",
                     "title": "synthetic selftest PR"}}

    # C1: own-PR wait -> refuse.
    g1 = {"id": "g-900-900", "description": "synthetic selftest goal (never live)",
          "verification": {"preconditions": [wait]}}
    v1 = evaluate_precondition("g-900-900", wait, goal_record=g1, pr_facts=facts)
    cases.append(("C1 own-PR wait refuses", bool(v1.get("refuse")),
                  f"refuse={v1.get('refuse')} bindings={len(v1.get('bindings') or [])}"))

    # C2: another goal's PR -> allow.
    g2 = {"id": "g-901-901", "description": "synthetic other goal (never live)",
          "verification": {"preconditions": [wait]}}
    v2 = evaluate_precondition("g-901-901", wait, goal_record=g2, pr_facts=facts)
    cases.append(("C2 other-goal PR allowed", not v2.get("refuse"),
                  f"refuse={v2.get('refuse')}"))

    # C3: unreadable code host -> fail open (UNMEASURED), never refuse.
    v3 = evaluate_precondition("g-900-900", wait, goal_record=g1, pr_facts={})
    cases.append(("C3 unreadable host fails open", not v3.get("refuse"),
                  f"refuse={v3.get('refuse')}"))

    ok = all(c[1] for c in cases)
    for name, passed, detail in cases:
        print(f"  {'PASS' if passed else 'FAIL'} {name} ({detail})")
    print(f"selftest: {'ALL PASS' if ok else 'FAIL'} (3 cases)")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(
        description=("Standing check: goals parked behind a stored or free-form wait "
                     "on their own pull request (read-side; never clears). g-370-12379."),
    )
    ap.add_argument("--source", choices=["world", "agent", "both"], default="both",
                    help="Queue source to scan (default: both).")
    ap.add_argument("--output", choices=["json", "human"], default="human",
                    help="Report shape (default: human).")
    ap.add_argument("--window-hours", type=float, default=None,
                    help="Second-signal window: flag a named PR past this many hours "
                         "of own-PR wait age. Default: derived from the live store "
                         "(oldest flagged wait's age, floored at 6 h).")
    ap.add_argument("--post-board", action="store_true",
                    help="Post the flag list to the coordination board (the queue-review "
                         "ask of 2026-12-26: name the goal and the PR once a day).")
    ap.add_argument("--selftest", action="store_true",
                    help="Run the offline positive control (three synthetic waits, "
                         "no queue or code-host reads) and exit 0 on ALL PASS.")
    args = ap.parse_args()

    if args.selftest:
        return _selftest()

    sources = ["world", "agent"] if args.source == "both" else [args.source]
    all_goals = []
    for s in sources:
        all_goals.extend(_read_goals(s))
    active = _non_terminal(all_goals)

    flagged = []          # goals the gate would refuse today
    unmeasured = []       # waits whose PR facts could not be read (never clean)
    pr_waits_total = 0    # census denominator: goals with a recognised PR wait
    freeform_hits = []    # free-form defer PR waits (the 2026-12-17 shape)
    oldest_wait_age_h = 0.0

    for g in active:
        gid = g.get("id")
        entries = _pr_wait_entries(g)
        freeform = _freeform_pr_waits(g)
        if not entries and not freeform:
            continue
        pr_waits_total += 1

        # Collect every PR number this goal waits on (stored + free-form).
        pr_numbers = []
        for e in entries:
            pr_numbers.extend(landing_prs(e))
        for n in freeform:
            pr_numbers.append(n)
        pr_numbers = sorted(set(pr_numbers), key=int)

        # Resolve the repo and the code-host facts for each PR.
        repo = None
        for e in entries:
            repo = _resolve_repo(e, g)
            if repo:
                break
        if not repo and freeform:
            repo = _resolve_repo({}, g)
        facts = _gh_pr_facts(pr_numbers, repo) if repo else {}

        # Age of this goal's own-PR wait (from its earliest stored wait stamp).
        wait_age_h = _wait_age_hours(g)
        oldest_wait_age_h = max(oldest_wait_age_h, wait_age_h)

        # Run the gate's own test on each stored entry.
        goal_refuse = None
        for e in entries:
            verdict = evaluate_precondition(gid, e, goal_record=g, pr_facts=facts)
            if verdict.get("refuse"):
                goal_refuse = verdict
                break

        # A wait with no repo or no facts is UNMEASURED, never clean.
        unreadable = [n for n in pr_numbers if n not in facts]
        if unreadable and not goal_refuse:
            unmeasured.append({"goal_id": gid, "source": g.get("_source"),
                               "prs": unreadable, "repo": repo})

        if goal_refuse:
            flagged.append({"goal_id": gid, "source": g.get("_source"),
                            "status": g.get("status"),
                            "prs": pr_numbers, "repo": repo,
                            "wait_age_hours": round(wait_age_h, 1),
                            "reason": (goal_refuse.get("reason") or "")[:400]})
        elif freeform:
            freeform_hits.append({"goal_id": gid, "source": g.get("_source"),
                                  "freeform_prs": freeform, "repo": repo})

    # Second signal: a named PR absent from the sequencer order, or present with
    # has_ready false, past the window. The window is derived from the live store
    # when not given: the oldest flagged wait's age, floored at the minimum.
    window = args.window_hours if args.window_hours is not None else max(
        _MIN_WINDOW_HOURS, oldest_wait_age_h)
    seq_states = _sequencer_pr_states()
    seq_flags = []
    if seq_states:  # an unreadable order is UNMEASURED, never clean
        for row in flagged + freeform_hits:
            for n in row.get("prs", []) or list(row.get("freeform_prs", {}).keys()):
                st = seq_states.get(n)
                if st is None or not st.get("has_ready", False):
                    if row.get("wait_age_hours", 0) >= window or st is None:
                        seq_flags.append({"goal_id": row["goal_id"], "pr": n,
                                          "in_order": bool(st and st.get("in_order")),
                                          "has_ready": bool(st and st.get("has_ready"))})

    rows = {"scanned": len(all_goals), "non_terminal": len(active),
            "pr_wait_goals": pr_waits_total, "flagged": flagged,
            "unmeasured": unmeasured, "freeform_hits": freeform_hits,
            "seq_flags": seq_flags, "window_hours": round(window, 1),
            "oldest_wait_age_hours": round(oldest_wait_age_h, 1),
            "sequencer_readable": bool(seq_states)}

    if args.output == "json":
        print(json.dumps(rows, indent=2, default=str))
    else:
        print(f"own-pr-wait-check: scanned={rows['scanned']} "
              f"non_terminal={rows['non_terminal']} "
              f"pr_wait_goals={rows['pr_wait_goals']} "
              f"flagged={len(flagged)} unmeasured={len(unmeasured)} "
              f"freeform={len(freeform_hits)}")
        for r in flagged:
            print(f"  FLAG {r['goal_id']} [{r['source']}] status={r['status']} "
                  f"PRs={r['prs']} age={r['wait_age_hours']}h")
        for r in unmeasured:
            print(f"  UNMEASURED {r['goal_id']} [{r['source']}] PRs={r['prs']} "
                  f"(code host unreadable — never clean)")
        for r in freeform_hits:
            print(f"  FREEFORM {r['goal_id']} [{r['source']}] "
                  f"PRs={list(r['freeform_prs'].keys())}")
        if seq_flags:
            print(f"  SECOND SIGNAL (past {window}h window):")
            for r in seq_flags:
                print(f"    {r['goal_id']} PR {r['pr']} "
                      f"in_order={r['in_order']} has_ready={r['has_ready']}")

    # Machine-readable summary line for the monitor-tick caller.
    print(f"SUMMARY flagged={len(flagged)} unmeasured={len(unmeasured)} "
          f"freeform={len(freeform_hits)} seq_flags={len(seq_flags)}",
          file=sys.stderr)

    if args.post_board and (flagged or freeform_hits):
        _post_board_notice(rows)

    return 0


def _wait_age_hours(g):
    """Hours since this goal's earliest stored wait was stamped, or 0.0 when the
    goal carries no stamped wait. Reads the wait hygiene stamp if present."""
    pcs = (g.get("verification") or {}).get("preconditions") or []
    earliest = None
    for p in pcs:
        if not isinstance(p, dict):
            continue
        for key in ("stored_at", "stamped_at", "created_at", "set_at"):
            v = p.get(key)
            if isinstance(v, str) and v:
                try:
                    t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
                    if earliest is None or t < earliest:
                        earliest = t
                except Exception:
                    pass
    if earliest is None:
        # Fall back to the goal's started/claimed time.
        for key in ("started", "claimed_at", "created_at"):
            v = g.get(key)
            if isinstance(v, str) and v:
                try:
                    earliest = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
                    break
                except Exception:
                    pass
    if earliest is None:
        return 0.0
    now = dt.datetime.now(dt.timezone.utc)
    if earliest.tzinfo is None:
        earliest = earliest.replace(tzinfo=dt.timezone.utc)
    return max(0.0, (now - earliest).total_seconds() / 3600.0)


def _post_board_notice(rows):
    """Post the flag list to the coordination board (the queue-review ask of
    2026-12-26: name the goal and the PR once a day, and say who can move it).
    Read-only in spirit: it reports, it never clears."""
    lines = ["OWN-PR WAIT STANDING CHECK (g-370-12379) — goals parked behind a wait "
             "on their own pull request:"]
    for r in rows["flagged"]:
        lines.append(f"  {r['goal_id']} [{r['source']}] status={r['status']} "
                     f"PRs={','.join('#' + n for n in r['prs'])} "
                     f"age={r['wait_age_hours']}h — a seat can clear it (store a "
                     f"seat-turn wait instead, or land the PR).")
    for r in rows["freeform_hits"]:
        lines.append(f"  {r['goal_id']} [{r['source']}] free-form defer names "
                     f"PRs={','.join('#' + n for n in r['freeform_prs'])}")
    if rows["unmeasured"]:
        lines.append(f"  UNMEASURED (code host unreadable, never clean): "
                     f"{', '.join(r['goal_id'] for r in rows['unmeasured'])}")
    lines.append(f"census: pr_wait_goals={rows['pr_wait_goals']} "
                 f"flagged={len(rows['flagged'])} unmeasured={len(rows['unmeasured'])}")
    body = "\n".join(lines)
    try:
        from _runtime_bash import bash_cmd  # guard-580: never a bare bash argv
        subprocess.run(
            bash_cmd(SCRIPT_DIR / "board-post.sh",
                     "--channel", "coordination", "--type", "finding",
                     "--tags", "own-pr-wait,standing-check,g-370-12379"),
            input=body, capture_output=True, text=True, timeout=30)
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())