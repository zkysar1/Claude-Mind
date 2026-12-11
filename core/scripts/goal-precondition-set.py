#!/usr/bin/env python3
"""goal-precondition-set.py — store ONE structured precondition on a goal ().

THE GAP. A worker that releases a goal while a named gate is still shut must store
that gate as a machine-evaluable predicate in verification.preconditions (worker-loop
SKILL.md, release path). The only field writer, aspirations-update-goal.sh, refuses a
dotted path and REPLACES the whole verification object, so a hand-rolled write drops
every outcome, check or other precondition it did not rebuild (guard-2444). Four
Bodies on four goals spent their reads re-deriving that one write (g-374-703,
g-374-395, g-374-1243, g-374-1623). The last of them released without storing a new
wait, so the goal's old safety net, already in the past, kept passing and another
Body claimed the goal six minutes later.

WHAT IT DOES, in order; each step refuses rather than guesses:
  1. Reads the entry, a JSON object with a non-empty string id and a type that
     predicate.py owns, from --entry-file or --entry-stdin.
  2. Evaluates it once, live (predicate.evaluate with command_cache=False). An entry
     the evaluator cannot evaluate fails closed for ever (passed False, evaluable
     False), so storing it would freeze the goal: refused. An entry that PASSES now is
     stored with a warning, because it does not withhold the goal (holds_now false).
  3. Reads the goal's full record, exactly one live copy (goal-field-append.py's read).
  4. Builds the new verification from the one it read: the entry with the same id is
     replaced in place, or the entry is appended. Nothing else changes. A goal that
     holds none (null or absent) starts from {outcomes: [], checks: [],
     preconditions: []} (g-115-16247).
  4b. Refuses an entry whose clearing event is the goal's OWN pull request landing (a
     pr_merged or pr_ready wait, or a lone merge-probe command, on a PR this goal's record
     or the entry's own text ties to its branch, or whose head branch the code host reports
     as this goal's): the selector withholds a goal whose wait is unmet, so no Body can claim
     it when its merge turn opens (g-370-12187, g-374-2064 and PR 1222). The test is
     gates.defer_self_artifact.evaluate_precondition, the one the daemon's update-goal runs
     as Layer 0e; here it also gets the code host's word. The refusal names what to store
     instead, a seat-turn wait (dev-sequencer-waits-gate.sh). The one override is
     --force-defer "<who lands the PR and why>", passed on to the daemon. An unchanged
     entry is never refused: it introduces nothing.
  5. Re-reads just before the write and refuses if verification moved. The daemon's
     field-sha256 compare covers text fields only, so this re-read is the guard here;
     a writer landing in the gap between it and the write is not caught.
  6. Writes the whole object with aspirations-update-goal.sh --value-stdin.
  7. Reads back and checks what the write could have broken: verification is an
     object (guard-6581), the entry is stored as given, every other entry is unchanged
     and in order, and PRE minus preconditions equals POST minus preconditions
     (guard-2444, compared with the PRE read, never with the object built here; for a
     goal that held none, PRE is the empty lists).

Usage:
  bash core/scripts/goal-precondition-set.sh [--source world|agent] <goal-id> \\
      (--entry-file <path> | --entry-stdin) [--dry-run]

Exit codes: 0 written, unchanged, or a clean --dry-run; 2 usage or a refused entry;
3 unsafe read; 4 verification is set but is not an object; 6 the write failed; 7 the read-back
did not match (the PRE object is printed for repair); 9 verification moved before
the write (nothing written; re-run).
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
import predicate as _predicate  # noqa: E402  (owns the predicate types and the evaluator)


def _load_gfa():
    # goal-field-append.py owns the full-record read rules (exactly one live copy,
    # never a projected record, guard-1251); reuse them rather than keep a second copy.
    spec = importlib.util.spec_from_file_location("goal_field_append", SCRIPTS / "goal-field-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_gfa = _load_gfa()

RC_OK = 0
RC_USAGE = 2
RC_READ_UNSAFE = 3
RC_FIELD_SHAPE = 4
RC_WRITE_FAILED = 6
RC_VERIFY_FAILED = 7
RC_CONCURRENT_MODIFICATION = 9

# Where a goal that holds no verification (null or absent) starts from ().
NO_VERIFICATION = {"outcomes": [], "checks": [], "preconditions": []}


def _die(code: int, msg: str, **extra):
    print(json.dumps({"ok": False, "rc": code, "error": msg, **extra}, indent=2, ensure_ascii=False),
          file=sys.stderr)
    sys.exit(code)


# --- pure helpers (the regression tests call these directly) -------------------

def entry_problem(entry) -> "str | None":
    """Why this entry cannot be stored, or None. Shape only; evaluation is separate."""
    if not isinstance(entry, dict):
        return f"the entry must be a JSON object, got {type(entry).__name__}"
    pid = entry.get("id")
    if not isinstance(pid, str) or not pid.strip():
        return "the entry needs a non-empty string 'id' (it is the key a later write replaces by)"
    ptype = _predicate.normalize_check(entry).get("type")
    if ptype not in _predicate.PREDICATE_TYPES:
        return (f"unknown predicate type {entry.get('type')!r}; predicate.py knows: "
                + ", ".join(sorted(_predicate.PREDICATE_TYPES)))
    return None


def merge_entry(verification: dict, entry: dict) -> "tuple[dict, str]":
    """The new verification object and the action taken: replaced, added or unchanged.

    Only verification['preconditions'] differs from the input; the input is not mutated.
    """
    new = copy.deepcopy(verification)
    pcs = new.get("preconditions")
    pcs = list(pcs) if isinstance(pcs, list) else []
    for i, cur in enumerate(pcs):
        if isinstance(cur, dict) and cur.get("id") == entry["id"]:
            if cur == entry:
                return new, "unchanged"
            pcs[i] = copy.deepcopy(entry)
            new["preconditions"] = pcs
            return new, "replaced"
    pcs.append(copy.deepcopy(entry))
    new["preconditions"] = pcs
    return new, "added"


def verify_post(pre: dict, post, entry: dict) -> "list[str]":
    """Problems with the stored verification, judged against the PRE read."""
    if not isinstance(post, dict):
        return [f"verification is stored as {type(post).__name__}, not an object (guard-6581)"]
    problems = []
    pre_rest = {k: v for k, v in pre.items() if k != "preconditions"}
    post_rest = {k: v for k, v in post.items() if k != "preconditions"}
    if pre_rest != post_rest:
        lost = sorted(set(pre_rest) - set(post_rest))
        changed = sorted(k for k in pre_rest if k in post_rest and pre_rest[k] != post_rest[k])
        problems.append(f"keys beside preconditions changed (lost {lost}, changed {changed}, guard-2444)")
    pre_pcs = pre.get("preconditions") if isinstance(pre.get("preconditions"), list) else []
    post_pcs = post.get("preconditions") if isinstance(post.get("preconditions"), list) else []
    stored = [p for p in post_pcs if isinstance(p, dict) and p.get("id") == entry["id"]]
    if len(stored) != 1 or stored[0] != entry:
        problems.append(f"entry {entry['id']!r} is not stored exactly once as given ({len(stored)} found)")
    others_pre = [p for p in pre_pcs if not (isinstance(p, dict) and p.get("id") == entry["id"])]
    others_post = [p for p in post_pcs if not (isinstance(p, dict) and p.get("id") == entry["id"])]
    if others_pre != others_post:
        problems.append("another precondition entry changed, was lost or moved")
    return problems


# --- store access ----------------------------------------------------------------

def _verification_of(goal_id: str, source: str):
    """The goal's verification object, or None when it holds none (null or absent)."""
    row = _gfa.read_goal(goal_id, source)
    v = row.get("verification")
    if v is not None and not isinstance(v, dict):
        _die(RC_FIELD_SHAPE, f"{goal_id} verification is a {type(v).__name__}, not an object "
                             "(guard-6581); this script will not replace it")
    return v


def _write(goal_id: str, source: str, verification: dict, force_defer: "str | None" = None):
    override = ["--force-defer", force_defer] if force_defer else []
    return _gfa._run(bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source, *override,
                              goal_id, "verification", "--value-stdin"),
                     input=json.dumps(verification, ensure_ascii=False))


def _pr_facts(entry: dict) -> dict:
    """{pr number: {headRefName, title}} the code host reports for each pull request the wait
    ends on, or {} for any it cannot read (a gate that cannot run allows, guard-142).

    Lane 3 of evaluate_precondition: a Body records a PR against its head commit as often as
    against its branch, so the goal's own words miss most waits on its own PR, and the PR's own
    head branch does not (g-370-12187). The daemon never makes this call: no network in a write path."""
    facts: dict = {}
    try:
        from gates.defer_self_artifact import landing_prs
        repo = entry.get("repo")
        if not (isinstance(repo, str) and repo.strip()):
            m = re.search(r"--repo[\s=]+([\w.-]+/[\w.-]+)", str(entry.get("command") or ""))
            repo = m.group(1) if m else None
        for n in landing_prs(entry) if repo else []:
            res = _gfa._run(["gh", "pr", "view", n, "--repo", repo.strip(), "--json", "headRefName,title"],
                            timeout=20)
            got = json.loads(res.stdout) if res.returncode == 0 else None
            if isinstance(got, dict):
                facts[n] = got
    except Exception:
        pass
    return facts


def own_pr_wait_refusal(goal_id: str, source: str, entry: dict) -> "str | None":
    """Why this wait is refused as the goal's OWN pull request landing, or None ().

    The test is the daemon's Layer 0e, gates.defer_self_artifact.evaluate_precondition. It runs
    here as well because a daemon that predates the layer answers 200 (rb-3051) and a refusal
    before the write costs no store round trip, and because only this side can ask the code host
    which goal a PR's head branch names (_pr_facts). The goal's record and the host are read
    only for an entry that waits on a landing. A gate that cannot run allows (guard-142)."""
    try:
        from gates.defer_self_artifact import evaluate_precondition, landing_prs
        if not landing_prs(entry):
            return None
        verdict = evaluate_precondition(goal_id, entry, goal_record=_gfa.read_goal(goal_id, source),
                                        pr_facts=_pr_facts(entry))
    except Exception:
        return None
    return verdict["reason"] if verdict.get("refuse") else None


def _evaluate(entry: dict) -> dict:
    r = _predicate.evaluate(entry, command_cache=False)
    return {"passed": bool(r.passed), "evaluable": bool(r.evaluable), "reason": r.reason}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="goal-precondition-set",
                                 description="Store ONE structured precondition on a goal, merge-safe.")
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("goal_id")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--entry-file")
    src.add_argument("--entry-stdin", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force-defer", metavar="WHO_AND_WHY",
                    help="override the own-pull-request refusal: one line saying who lands the PR "
                         "and why no Body of this goal has to run the merge")
    a = ap.parse_args(argv)
    if a.force_defer is not None and (not a.force_defer.strip() or "\n" in a.force_defer):
        _die(RC_USAGE, "--force-defer needs one line saying who lands the pull request and why")

    try:
        raw = sys.stdin.read() if a.entry_stdin else Path(a.entry_file).read_text(encoding="utf-8")
    except OSError as exc:
        _die(RC_USAGE, f"cannot read the entry: {exc}")
    try:
        entry = json.loads(raw)
    except json.JSONDecodeError as exc:
        _die(RC_USAGE, f"the entry is not valid JSON: {exc}")
    why = entry_problem(entry)
    if why:
        _die(RC_USAGE, why)

    ev = _evaluate(entry)
    if not ev["evaluable"]:
        _die(RC_USAGE, "the evaluator cannot evaluate this entry, so it would fail closed and "
                       f"withhold the goal for ever: {ev['reason']}", evaluation=ev)

    pre = _verification_of(a.goal_id, a.source)
    base = NO_VERIFICATION if pre is None else pre
    new, action = merge_entry(base, entry)
    if action != "unchanged" and a.force_defer is None:
        why = own_pr_wait_refusal(a.goal_id, a.source, entry)
        if why:
            print(why, file=sys.stderr)
            _die(RC_USAGE, f"{a.goal_id}: the wait is on the goal's own pull request. NOTHING WAS WRITTEN.")
    out = {"ok": True, "goal": a.goal_id, "entry_id": entry["id"], "action": action,
           "holds_now": not ev["passed"], "evaluation": ev, "written": False}
    if ev["passed"]:
        print(f"WARNING: {entry['id']} passes now ({ev['reason']}), so it does not withhold "
              f"{a.goal_id}; a wait needs a predicate that fails until its gate opens.", file=sys.stderr)
    if action == "unchanged" or a.dry_run:
        out["dry_run"] = a.dry_run
        out["preconditions_ids"] = [p.get("id") for p in new.get("preconditions") or [] if isinstance(p, dict)]
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return RC_OK

    if _verification_of(a.goal_id, a.source) != pre:
        _die(RC_CONCURRENT_MODIFICATION, f"verification on {a.goal_id} changed since it was read. "
                                         "NOTHING WAS WRITTEN; re-run to rebuild from the new value.")
    res = _write(a.goal_id, a.source, new, a.force_defer)
    if res.returncode != 0:
        _die(RC_WRITE_FAILED, f"aspirations-update-goal.sh rc={res.returncode}: "
                              f"{(res.stderr or res.stdout or '').strip()[:600]}")
    post = _gfa.read_goal(a.goal_id, a.source).get("verification")
    problems = verify_post(base, post, entry)
    if problems:
        _die(RC_VERIFY_FAILED, "the read-back does not match: " + "; ".join(problems)
             + ". Restore with the pre_verification object below.", pre_verification=pre)
    out["written"] = True
    out["preconditions_ids"] = [p.get("id") for p in post.get("preconditions") or [] if isinstance(p, dict)]
    out["confirm_read"] = "agreed"
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return RC_OK


if __name__ == "__main__":
    sys.exit(main())
