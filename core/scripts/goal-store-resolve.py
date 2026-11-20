#!/usr/bin/env python3
"""goal-store-resolve.py — which queue holds a goal, and does it carry blocker evidence?

Called by iteration-close.sh at every phase entry so `--source` is DERIVED from the
goal id instead of demanded from the caller, and by do_verify before a
`--status blocked` write so the refusal comes with a shell-level remedy.

WHY (measured 2026-08-30, coach, small-model Bodies): a Body that had
correctly diagnosed a human-gated block (a third-party API returning 403 until
the operator re-authorizes the app) tried `iteration-close.sh --phase verify
--status blocked` FOUR times — with `--source external` (not a store), then
`--source agent` (the wrong store), then `--source world` (right store, but the
daemon refused `blocker_ref_required_for_blocked_status` with a remedy that
names an HTTP header). Every recovery hint parroted the Body's own invalid
`--source` back as the retry command. The goal never recorded its block.

SECOND DEFECT (measured 2026-10-14, alpha, closing g-115-11911): the probe reads the
aspiration the id's `g-<n>-` prefix names, but a groom rehome (g-353-65) moves a goal to
another aspiration under the SAME id. 24 pending goals rehomed asp-115 -> asp-378 had no row
left in asp-115, so `iteration-close.sh --phase verify --source world` refused each with
"found in neither queue" and the goal could not close. probe() now asks the per-goal query,
which is keyed on the id, when the prefix aspiration answered and does not hold the goal.

    goal-store-resolve.py --goal <id> [--source <given>]
        stdout line 1: the resolved store (world|agent); line 2 (optional): a
        note when the resolved store differs from the given one.
        rc 0 resolved | 1 refused (stderr says why) | 2 unknown (probe
        unavailable — daemon down or an id with no derivable aspiration): the
        caller keeps its own value.
    goal-store-resolve.py --goal <id> --source <store> --blocker-evidence
        rc 0 the goal carries blocker_ref or a non-empty blocked_by |
        1 it carries neither | 2 unknown.
    goal-store-resolve.py --goal <id> --source <store> --sid <session> --completed-elsewhere
        Did a session OTHER than <session> already COMPLETE this goal? (g-115-12671)
        stdout: one JSON line {goal, sid, verdict, status, completed_by_sid, completed_at}.
        rc 0 completed-elsewhere (STOP working it; a close would sit on that session's
        record) | 1 not completed, or completed by <session> itself | 2 unknown (no
        clean read of the record, no <session>, or completed with no completed_by_sid
        to compare). Read through the single-goal query, not the whole aspiration.

`decide()` and `completed_elsewhere()` are pure and branch-tested; the probe is the
daemon-only aspirations-read.sh wrapper (never a direct store read — guard-996).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _runtime_bash import bash_cmd  # noqa: E402  guard-580/581: never a bare "bash" argv[0]
from _dependency_graph import norm_blocked_by  # noqa: E402  pure shared normalizer (guard-4622)

STORES = ("world", "agent")


def decide(goal_id: str, given: str | None, holders: list[str] | None):
    """(store, note, error). `holders` = stores that hold the goal, or None when the
    probe was unavailable (unknown, not absent)."""
    given = (given or "").strip()
    known = holders is not None
    holders = [s for s in STORES if holders and s in holders]
    if given in STORES:
        if not known or given in holders:
            return given, None, None
        if holders:
            return (holders[0],
                    f"--source {given} does not hold {goal_id}; it lives in the "
                    f"{holders[0]} queue — using --source {holders[0]}", None)
        return None, None, f"{goal_id} was found in neither queue (probed world and agent)"
    if holders:
        why = f"('{given}' is not a store — only world|agent are)" if given else "(--source omitted)"
        return holders[0], f"resolved --source {holders[0]} from the goal id {why}", None
    if given:
        tail = ("could not resolve it from the goal id either" if not known
                else f"{goal_id} was found in neither queue")
        return None, None, f"--source must be world or agent (got '{given}'), and {tail}"
    if not known:
        return None, None, "--source omitted and it could not be resolved from the goal id"
    return None, None, f"--source omitted and {goal_id} was found in neither queue"


def has_blocker_evidence(record: dict) -> bool:
    if str(record.get("blocker_ref") or "").strip():
        return True
    # blocked_by is POLYMORPHIC in the live store: measured 2026-09-01 (zeta,
    # Linux 6.8.0-137-generic) across 2751 goals -> 160 list, 2 bare str
    # ( -> '',  -> ''). A bare-string
    # dependency IS blocker evidence; a list-only test reads it as ABSENT, so
    # iteration-close.sh's blocked-status gate refuses the write and prints
    # "it has none (no blocker_ref, no blocked_by)" about a goal that has one,
    # then steers the caller toward filing a redundant blocker. Fails closed,
    # so nothing unsafe shipped -- but the refusal reason is false. guard-5479
    # (blocked_by polymorphism) + guard-4622 (the non-adopter of a shared
    # normalizer keeps a quietly narrower predicate): the shared normalizer is
    # the one reader of this shape, so evidence means "at least one non-blank
    # dependency id" here exactly as it does for every sibling consumer.
    return bool(norm_blocked_by(record.get("blocked_by")))


def _same_sid(a: str, b: str) -> bool:
    """Session ids compare without dashes or case: a sid is a UUID that some writers
    stamp bare (32 hex) and others dashed."""
    return a.replace("-", "").lower() == b.replace("-", "").lower()


def completed_elsewhere(record: dict | None, sid: str) -> tuple[str, dict]:
    """(verdict, evidence): did a session other than `sid` already COMPLETE this goal?

    g-369-369, 2026-10-16: a Body took the goal over, the original holder completed it
    (`completed_by_sid` stamped by the daemon at that transition), and the taker worked the
    finished goal for another 4 h. Nothing on the taker's side read the goal's own status.

      completed-elsewhere  status completed and `completed_by_sid` names another session.
      completed-by-self    status completed and `completed_by_sid` is `sid`.
      not-completed        any other status.
      unknown              no record, no `sid`, or completed with no `completed_by_sid`
                           to compare (a record older than the stamp). Never a verdict
                           either way: the caller falls back to what it did before.

    `completed_by_sid` is the daemon's first-wins stamp, so it names the session that
    completed the goal and no later writer can have replaced it.
    """
    sid = (sid or "").strip()
    if not isinstance(record, dict) or not sid:
        return "unknown", {}
    status = str(record.get("status") or "").strip().lower()
    by = str(record.get("completed_by_sid") or "").strip()
    evidence = {"status": status or None, "completed_by_sid": by or None,
                "completed_at": record.get("completed_at") or None,
                "outcome_class": record.get("outcome_class") or None}
    if status != "completed":
        return "not-completed", evidence
    if not by:
        return "unknown", evidence
    return ("completed-by-self" if _same_sid(by, sid) else "completed-elsewhere"), evidence


def _read_aspiration(store: str, asp_id: str) -> dict | None:
    """The aspiration record from one store via the daemon wrapper, or None when
    that store did not answer with one (unreachable, absent, error payload)."""
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-read.sh", "--source", store, "--id", asp_id),
                              capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    rec = data if isinstance(data, dict) else (data[0] if data else None)
    if not isinstance(rec, dict) or "goals" not in rec:
        return None
    return rec


def _query_holders(goal_id: str) -> dict:
    """{store: goal-record} from the per-goal query, which is keyed on the goal's id and
    so finds a goal that no longer sits in the aspiration its id names. {} when the query
    did not answer (rc != 0, empty or non-list payload) or matched nothing.

    A groom rehome (g-353-65) moves a goal under the SAME id and leaves a superseded
    pointer in the old aspiration (rb-12686). The query is union-only, so each row carries
    the `source` queue it came from. Where one queue holds both the pointer and the live
    copy the live copy is kept: a blocker-evidence check must read the record the goal
    runs on, and a lone pointer is kept only when nothing else matches."""
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"),
                              capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return {}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        return {}
    found: dict = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("id") != goal_id or row.get("source") not in STORES:
            continue
        held = found.get(row["source"])
        if held is None or held.get("status") == "superseded":
            found[row["source"]] = row
    return found


def probe(goal_id: str):
    """({store: goal-record}, known) — known=False when no store answered at all."""
    m = re.match(r"^g-(\d+)-", goal_id or "")
    if not m:
        return {}, False
    asp_id = f"asp-{m.group(1)}"
    found, answered = {}, False
    for store in STORES:
        rec = _read_aspiration(store, asp_id)
        if rec is None:
            continue
        answered = True
        for g in rec.get("goals") or []:
            if isinstance(g, dict) and g.get("id") == goal_id:
                found[store] = g
                break
    if answered and not found:
        found = _query_holders(goal_id)
    return found, answered


def main(argv: list[str]) -> int:
    goal_id, given, evidence, sid, elsewhere = "", None, False, "", False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--goal" and i + 1 < len(argv):
            goal_id = argv[i + 1]; i += 2
        elif a == "--source" and i + 1 < len(argv):
            given = argv[i + 1]; i += 2
        elif a == "--sid" and i + 1 < len(argv):
            sid = argv[i + 1]; i += 2
        elif a == "--blocker-evidence":
            evidence = True; i += 1
        elif a == "--completed-elsewhere":
            elsewhere = True; i += 1
        else:
            i += 1
    if not goal_id:
        print("goal-store-resolve: --goal required", file=sys.stderr)
        return 2
    if elsewhere:
        # The single-goal query (0.04-0.31 s), not probe(): probe() reads the whole
        # aspiration (2.09 s for ) and this runs on every worker close. Only a
        # CLEAN row counts -- `read_from` marks a peer-mirror row, which can lag the store
        # of record (iteration-close.sh _refuse_candidate_close reads it the same way).
        clean = {s: r for s, r in _query_holders(goal_id).items() if not r.get("read_from")}
        if given in STORES:
            rec = clean.get(given)
        else:
            rec = next(iter(clean.values())) if len(clean) == 1 else None
        verdict, ev = completed_elsewhere(rec, sid)
        print(json.dumps({"goal": goal_id, "sid": sid, "verdict": verdict, **ev}))
        return {"completed-elsewhere": 0, "not-completed": 1, "completed-by-self": 1}.get(verdict, 2)
    found, answered = probe(goal_id)
    if evidence:
        store = given if given in STORES else (sorted(found)[0] if found else None)
        rec = found.get(store) if store else None
        if rec is None:
            return 2
        return 0 if has_blocker_evidence(rec) else 1
    store, note, error = decide(goal_id, given, list(found) if answered else None)
    if error:
        print(error, file=sys.stderr)
        return 1
    if store is None:
        return 2
    print(store)
    if note:
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
