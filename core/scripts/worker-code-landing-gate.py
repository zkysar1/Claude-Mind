#!/usr/bin/env python3
"""worker-code-landing-gate.py — land a worker Body's code commits on the target ref
inside the close, so a fix stops stranding on refs/workers (g-306-705, O1).

WHY. A worker Body closes code goals while the fix sits only on its worker ref:
the carrier push (iteration-push.sh --push-worker-ref) delivers the COMMITS to the
remote, but the reducer-side consume (worker-ref-consume.sh) does not keep up, so
goals read completed while nothing is on the main branch. Measured instances
filing this goal: g-306-702 (15 carriers, 103 non-no-op commits, 20 goals with
nothing on main), g-378-18226/18227/18269, g-378-18519 (whose detector, as
written, fails 2 of its 10 tests on current main — it could not simply be
carried). A fix on a worker ref is tested against the base the worker started
from, not the main it must join (rb-7795, rb-12510).

WHAT IT DOES, in order (each step is cheap until the last):
  1. Resolve the unit's commits: `git rev-list --no-merges <target>..HEAD` restricted to
     commits whose diff touches a framework path (core/, .claude/, CLAUDE.md),
     then attributed to THIS unit two ways: the commit message names the goal id,
     or the commit touches a file the closing session itself wrote since the claim (the
     per-agent edit ledger, uncommitted-edits.jsonl, rows stamped with the session id, read as
     domain-suite-gate.py step 2b reads them but for the closing session's own id alone: a
     wider set makes that gate run more often and would land more commits here). A row of
     another session, or of none, is someone else's file. The ledger's own goal_id stamp
     is not used: until g-378-18813 (2026-12-15) the recorder took the agent-wide in-flight goal,
     the reducer's, before the Body's own, and rows written before a box ran that fix keep that
     stamp; a change seen in a Bash command carries none (measured g-378-18588: 60 of one
     worker's 196 stamped rows named a goal it never claimed, and 554 of its 750 rows carried
     none). When the claim time is not readable (no
     live record with claimed_at, no --claim-ts) NOTHING is attributed: the ledger window
     cannot be bounded, and the whole ledger is every edit the agent ever made (g-378-18588:
     43 commits handed to a unit that wrote none). No attributed commit -> noop rc 0:
     the close proceeds on today's carrier path. A merge commit is never selected
     (it cannot be cherry-picked without -m, and what it brought in is another
     side's work), and a commit whose message names ANOTHER goal belongs to that
     goal whatever the ledger says (g-353-02).
  2. Fetch the target ref.
  3. Build a detached worktree at the target tip (git worktree add --detach).
  4. Cherry-pick the unit's commits onto it, oldest first, NEVER force and never
     --squash (downstream sweeps test SHA containment, guard-3465). A conflict is a
     verdict refusal. A commit whose patch the target already carries (an empty
     pick) is skipped, and when every selected commit is skipped the verdict is
     NOOP (g-353-02).
  5. Re-run the unit's own tests there (--test-cmd, the caller's scoped command,
     e.g. pytest's file list), bounded; iteration-close.sh passes none today, so the step
     is idle in the close path (g-378-18588). With --discriminating-test, prove it in
     BOTH directions on that base: green with the commits, and red when the
     commits are reverted in the worktree and re-applied (guard-1780 mutation
     proof, measured on the target base rather than the worker's base).
  6. Push the worktree HEAD to the target ref (never force; a rejected push is a
     verdict refusal — the tip moved while the unit ran).
  7. Read containment: commit-reachability.py on the pushed tip must say LANDED.
     A false LANDED ends the investigation; every unreadable signal stays
     non-LANDED (the fail-safe direction, same contract as that script).
  8. rc 1 (verdict refusal) writes the reason to --refuse-note-file (the caller
     appends it to the goal and refuses the close). Any other rc is a gate fault
     and fails OPEN with a WARN, exactly like domain-suite-gate.py step 4: this
     gate must never refuse a close it could not measure.

OUT OF SCOPE (by the goal's own scope): units that change no code (the commit
attribution finds nothing), any force push, and the reducer-side consume, which
remains the path for what a worker cannot land here.

Usage (from iteration-close.sh do_verify, worker + completed + deep + not drained):
  python3 worker-code-landing-gate.py --goal <id> --source <world|agent> \
      --repo <project-root> [--target-ref origin/main] [--remote origin] \
      [--sid <sid>] [--agent <name>] [--claim-ts <iso>] [--ledger <path>] \
      [--test-cmd <argv...>] [--discriminating-test <rel-path>] \
      [--test-timeout <s>] [--refuse-note-file <path>] [--no-fetch] \
      [--dry-run] [--json]

Exit codes: 0 = landed or noop; 1 = verdict refusal (reason on stdout + file);
2 = usage error; 3 = gate fault (caller fails open with a WARN), an exception nothing else
caught included: Python's own exit status for one is 1, the refusal code (g-378-18850).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

# guard-580: a bare 'bash' argv[0] resolves to the System32 WSL stub on win32.
from _runtime_bash import BASH

# Framework paths a code-change unit touches. Deliberately narrow: the gate is
# for framework code, and a unit whose commits touch nothing here is not this
# gate's business (the goal's own scope line: "units that change no code" are
# out of scope, and a world-scripts unit has its own landing path).
FRAMEWORK_PATHS = ("core/", ".claude/", "CLAUDE.md")

# A goal id in a commit message names the unit that authored it ().
_GOAL_ID_RE = re.compile(r"\bg-\d+-\d+\b")

# Verdicts. Only NOT_LANDED_AFTER_LANDING / PUSH_REJECTED / CONFLICT /
# TESTS_RED / DISCRIMINATING_TEST_RED are refusals (rc 1). INCONCLUSIVE is a
# gate fault (rc 3, fail open). LANDED / NOOP are rc 0.
LANDED = "LANDED"
NOOP = "NOOP"
CONFLICT = "CONFLICT"
PUSH_REJECTED = "PUSH_REJECTED"
TESTS_RED = "TESTS_RED"
DISCRIMINATING_TEST_RED = "DISCRIMINATING_TEST_RED"
NOT_LANDED_AFTER_LANDING = "NOT_LANDED_AFTER_LANDING"
INCONCLUSIVE = "INCONCLUSIVE"

DEFAULT_TEST_TIMEOUT = 900  # the caller scopes; a whole suite does not belong here


def _git(repo: str, *args: str, timeout: int = 120,
         check: bool = False) -> tuple[int, str, str]:
    """Run a git command. Returns (rc, stdout, stderr) — never raises."""
    try:
        p = subprocess.run(["git", "-C", repo, *args],
                           capture_output=True, text=True, timeout=timeout)
        if check and p.returncode != 0:
            raise subprocess.CalledProcessError(p.returncode, args)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout after {timeout}s"
    except Exception as exc:  # noqa: BLE001 — a gate fault, not a crash
        return -2, "", f"{type(exc).__name__}: {exc}"


def _run(argv: list[str], cwd: str, timeout: int) -> tuple[int, str, str]:
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout after {timeout}s"
    except Exception as exc:  # noqa: BLE001
        return -2, "", f"{type(exc).__name__}: {exc}"


def _parse_iso(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def _goal_record(goal_id: str, source: str) -> dict | None:
    """The goal record via the store query, never the store directly.

    aspirations-query.sh takes `--goal-field id <id> --full` and answers a JSON LIST of
    records; it refuses `--goal` and `--source` with rc 2 (g-115-4733), which this call
    used to pass. The claim time was therefore never readable and every close ran on the
    WIDE ledger window, so a unit that changed no code was handed other units' commits
    (g-353-02). `source` stays in the signature: the query searches both stores, and a
    record whose own `source` matches is preferred when the id exists in both. A
    `superseded` copy, the pointer a re-homed goal leaves under its old prefix (its `started`
    is from the goal's first life and it has no `claimed_at`), is never the record
    (g-378-18588; domain-suite-gate.claim_record skips it the same way).

    The query path is relative to the cwd: iteration-close.sh runs the gate from the project
    root. From any other cwd the record reads as unreadable, and main() attributes nothing.
    """
    try:
        p = subprocess.run(
            [BASH, "core/scripts/aspirations-query.sh", "--goal-field", "id", goal_id,
             "--full"],
            capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return None
    if p.returncode != 0 or not p.stdout.strip():
        return None
    try:
        rec = json.loads(p.stdout)
    except ValueError:
        return None
    if isinstance(rec, list):
        cands = [r for r in rec if isinstance(r, dict)
                 and goal_id in (r.get("id"), r.get("goal_id"))
                 and r.get("status") != "superseded"]
        rec = next((r for r in cands if r.get("source") == source),
                   cands[0] if cands else None)
    return rec if isinstance(rec, dict) else None


def _edit_ledger_files(agent: str | None, ledger: str | None,
                       sids: set[str]) -> list[tuple[str, datetime]]:
    """(path, edit_ts) rows the closing session wrote, from this agent's edit ledger, oldest first.

    A row counts only when its `sid` is one of `sids`, the closing session's own id. The ledger
    is shared by every Body of the agent and by the sync sweeps, so a row stamped with another
    session, or with none, is someone else's file. domain-suite-gate.unit_sessions also adds the
    sessions the claim names; a wider set makes that gate run more often (safe there) and would
    land more commits here, so this gate keeps the narrow one. The `goal_id` stamp cannot say
    whose a row is: until g-378-18813 (2026-12-15) the recorder took the agent-wide in-flight
    goal, the reducer's, before the Body's own, and older rows keep that stamp; a change seen in
    a Bash command carries none (g-378-18588). No session id, no row counts.
    """
    if ledger:
        path = Path(ledger)
    elif agent:
        try:
            sys.path.insert(0, "core/scripts")
            from _paths import agent_dir  # type: ignore
            path = Path(agent_dir(agent)) / "session" / "uncommitted-edits.jsonl"
        except Exception:  # noqa: BLE001
            return []
    else:
        return []
    rows: list[tuple[str, datetime]] = []
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                f, ts = row.get("file"), _parse_iso(row.get("edit_ts"))
                sid = row.get("sid")
                if isinstance(sid, str) and sid in sids and isinstance(f, str) and ts is not None:
                    rows.append((f, ts))
    except OSError:
        return []
    rows.sort(key=lambda r: r[1])
    return rows


def _commits_touching(repo: str, sha: str, paths: tuple[str, ...]) -> bool:
    """Did commit `sha` change any file under `paths`?"""
    rc, out, _ = _git(repo, "show", "--pretty=format:", "--name-only", sha)
    if rc != 0:
        return False
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        if any(line.startswith(p) or line == p.rstrip("/") for p in paths):
            return True
    return False


def _commit_message(repo: str, sha: str) -> str:
    rc, out, _ = _git(repo, "log", "-1", "--pretty=%B", sha)
    return out if rc == 0 else ""


def _ledger_files_since(repo: str, shas: list[str], ledger_rows: list[tuple[str, datetime]],
                        claim_ts: datetime | None) -> set[str]:
    """Files touched by `shas`, restricted to ledger rows at/after the claim. With no claim time
    no row counts: the window cannot be bounded, and the whole ledger is every edit the agent
    ever made (g-378-18588)."""
    files: set[str] = set()
    for sha in shas:
        rc, out, _ = _git(repo, "show", "--pretty=format:", "--name-only", sha)
        if rc == 0:
            files.update(l.strip() for l in out.splitlines() if l.strip())
    if not files:
        return set()
    cutoff = claim_ts.timestamp() if claim_ts else None
    ledger_paths = {p for p, ts in ledger_rows
                    if cutoff is not None and ts.timestamp() >= cutoff - 300}
    # Normalize: ledger rows are project-root-relative; git paths are too.
    return {f for f in files if f in ledger_paths}


def _select_unit_commits(repo: str, target_ref: str, goal_id: str,
                         ledger_rows: list[tuple[str, datetime]],
                         claim_ts: datetime | None) -> tuple[list[str], str]:
    """(commit shas oldest-first, why). Empty list = noop."""
    rc, out, _ = _git(repo, "rev-list", "--no-merges", f"{target_ref}..HEAD")
    if rc != 0:
        return [], f"rev-list {target_ref}..HEAD failed: rc={rc}"
    shas = [s for s in out.splitlines() if s.strip()]
    if not shas:
        return [], "HEAD has no commits beyond the target ref"
    # Oldest first.
    shas.reverse()
    selected: list[str] = []
    why_bits: list[str] = []
    for sha in shas:
        if not _commits_touching(repo, sha, FRAMEWORK_PATHS):
            continue
        msg = _commit_message(repo, sha)
        # Digit boundary:  must not select a commit naming  ().
        msg_match = bool(re.search(r"(?<![\w-])" + re.escape(goal_id) + r"(?!\d)", msg))
        # A commit whose message names ANOTHER goal is that goal's unit: a ledger overlap
        # alone must not move it onto this close. A pull rewrote a file such a commit also
        # touched, and the next unit was handed it ().
        if not msg_match and _GOAL_ID_RE.search(msg):
            continue
        touched = _ledger_files_since(repo, [sha], ledger_rows, claim_ts)
        if msg_match or touched:
            selected.append(sha)
            why_bits.append(f"{sha[:10]}"
                            + ("(message)" if msg_match else "")
                            + (f"({len(touched)} ledger file(s))" if touched else ""))
    if not selected:
        return [], ("no commit in %s..HEAD both touches a framework path and is "
                    "attributed to %s (message or ledger)" % (target_ref, goal_id))
    return selected, "selected: " + ", ".join(why_bits)


def _already_on_target(worktree: str) -> bool:
    """True when the cherry-pick that just stopped is EMPTY, not conflicted: the target
    already carries this patch. A landing by this gate leaves the local originals ahead
    of the target by SHA for good, so the next close selects them again (g-353-02). An
    empty pick stops with CHERRY_PICK_HEAD set and a clean index and tree; a conflict
    leaves unmerged paths."""
    if _git(worktree, "rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD")[0] != 0:
        return False
    if _git(worktree, "ls-files", "-u")[1]:
        return False
    return (_git(worktree, "diff", "--quiet")[0] == 0
            and _git(worktree, "diff", "--cached", "--quiet")[0] == 0)


def _patch_carried(repo: str, worktree: str, target_ref: str, sha: str) -> bool:
    """True when the pick conflicted but the target already carries this commit's patch
    under another SHA (g-306-816): a landed unit's originals stay ahead of the target by
    SHA for good, so a later close selects them again, and the pick can conflict on
    drifted context even when the change is already on the target (an empty pick is
    `_already_on_target`; this is the conflicted twin). git cherry compares PATCHES, not
    SHAs: with <limit> = the commit itself, a '-' line for `sha` means a target commit
    carries the same change. 'no' (not carried) and 'unknown' (cherry cannot say) both
    stay a conflict — the fail-safe direction, same contract as commit-reachability.py.
    A merge limit is refused (g-353-02's merge-pick lesson): a merge's patch spans both
    parents, so its equivalence is meaningless here."""
    rc, parents, _ = _git(repo, "rev-list", "--parents", "-n", "1", sha)
    if rc != 0 or len(parents.split()) != 2:
        return False
    rc, out, _ = _git(repo, "cherry", target_ref, sha)
    if rc != 0:
        return False
    for ln in out.splitlines():
        sign, _, listed = ln.strip().partition(" ")
        if listed.startswith(sha):
            return sign == "-"
    return False


def _land_commits(repo: str, worktree: str, target_ref: str,
                  shas: list[str]) -> tuple[str, str, str | None]:
    """Cherry-pick `shas` onto the worktree (at target tip). Returns
    (verdict, detail, new_tip_sha). NOOP when the target already carries every patch."""
    picked: list[str] = []
    skipped: list[str] = []
    for sha in shas:
        rc, out, err = _git(worktree, "cherry-pick", "--no-edit", sha, timeout=300)
        if rc != 0:
            if _already_on_target(worktree):
                _git(worktree, "cherry-pick", "--skip")
                skipped.append(sha)
                continue
            _git(worktree, "cherry-pick", "--abort")
            if _patch_carried(repo, worktree, target_ref, sha):
                # The target already carries this patch under another SHA; the conflict
                # is drifted context, not a missing change ().
                skipped.append(sha)
                continue
            return (CONFLICT,
                    f"cherry-pick {sha[:10]} conflicted (rc={rc}): {err or out}",
                    None)
        picked.append(sha)
    already = (f"; already on {target_ref}: " + ", ".join(s[:10] for s in skipped)
               if skipped else "")
    if not picked:
        return (NOOP, f"every selected commit already has its patch on {target_ref}"
                      + already, None)
    rc, out, _ = _git(worktree, "rev-parse", "HEAD")
    tip = out if rc == 0 else None
    if tip is None:
        return (INCONCLUSIVE, "could not read the worktree tip after cherry-picks", None)
    return (LANDED, f"cherry-picked {len(picked)} commit(s): "
                    + ", ".join(s[:10] for s in picked) + already, tip)


def _run_tests(worktree: str, test_cmd: list[str], timeout: int,
               extra_env: dict | None = None) -> tuple[int, str, str]:
    env = dict(os.environ)
    # guard-955: a tmp-tree test run must never PUT to the production store.
    env.setdefault("STORAGE_BACKEND", "local")
    if extra_env:
        env.update(extra_env)
    return _run(test_cmd, cwd=worktree, timeout=timeout)


def _push(repo: str, worktree: str, remote: str, target_ref: str,
          tip: str) -> tuple[bool, str]:
    """Push the worktree tip to the target ref. NEVER force."""
    branch = target_ref.split("/", 1)[1] if "/" in target_ref else target_ref
    rc, out, err = _git(repo, "push", remote, f"{tip}:refs/heads/{branch}",
                        timeout=300)
    detail = err or out
    if rc == 0:
        return True, detail
    if "rejected" in detail and ("non-fast-forward" in detail or "fetch first" in detail):
        return False, ("push rejected (non-fast-forward): the target tip moved "
                       "while the unit ran — " + detail[:400])
    return False, f"push failed (rc={rc}): {detail[:400]}"


def _containment(repo: str, sha: str, target_ref: str, remote: str) -> tuple[bool, str]:
    """commit-reachability.py on the pushed tip; verdict must be LANDED."""
    argv = [sys.executable or "python3", "core/scripts/commit-reachability.py",
            "--sha", sha, "--repo", repo, "--target-ref", target_ref,
            "--remote", remote]
    rc, out, err = _run(argv, cwd=repo, timeout=300)
    if rc != 0:
        return False, f"reachability probe fault (rc={rc}): {err or out}"
    try:
        rep = json.loads(out)
    except ValueError:
        return False, f"reachability probe returned non-JSON: {out[:200]}"
    verdict = rep.get("verdict", INCONCLUSIVE)
    if verdict == LANDED:
        return True, rep.get("reason", "")
    return False, f"reachability verdict {verdict}: {rep.get('reason', '')}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", required=True, choices=["world", "agent"])
    ap.add_argument("--repo", default=".", help="project root (default: cwd)")
    ap.add_argument("--target-ref", default="origin/main")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--sid", default=os.environ.get("MIND_SID", ""))
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""))
    ap.add_argument("--claim-ts", default=None,
                    help="ISO claim time; without it, and without a claimed_at on the goal record, "
                         "nothing is attributed")
    ap.add_argument("--ledger", default=None)
    ap.add_argument("--test-cmd", nargs="+", default=None,
                    help="argv run in the worktree (the unit's own scoped tests)")
    ap.add_argument("--discriminating-test", default=None,
                    help="rel path of a test that must be green with the commits "
                         "and red when they are reverted (guard-1780 proof)")
    ap.add_argument("--test-timeout", type=int, default=DEFAULT_TEST_TIMEOUT)
    ap.add_argument("--refuse-note-file", default=None)
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    repo = os.path.abspath(args.repo)
    result = {"goal": args.goal, "verdict": INCONCLUSIVE, "reason": "",
              "commits": [], "landed_tip": None, "dry_run": bool(args.dry_run)}

    # ── 1. Resolve the unit's commits ────────────────────────────────────────
    rc, _, err = _git(repo, "rev-parse", "--git-dir")
    if rc != 0:
        result["verdict"] = INCONCLUSIVE
        result["reason"] = f"{repo} is not a git repository: {err}"
        print(json.dumps(result))
        return 3

    rec = _goal_record(args.goal, args.source)
    claim_ts = _parse_iso(args.claim_ts)
    if claim_ts is None and rec:
        # `claimed_at` alone: `started` is stamped once, at the goal's FIRST claim, so for a
        # goal that was released and re-claimed, or a recurring one, it opens the window early.
        claim_ts = _parse_iso(rec.get("claimed_at"))
    if claim_ts is None:  # no claim time, no window: attribute nothing ()
        shas, why = [], (f"the claim time of {args.goal} is not readable (no live record with "
                         "claimed_at, and no --claim-ts), so no window can be bounded; "
                         "nothing is attributed to this close")
    else:
        sids = {args.sid.strip()} - {""}  # the closing session's own writes, see _edit_ledger_files
        shas, why = _select_unit_commits(
            repo, args.target_ref, args.goal,
            _edit_ledger_files(args.agent, args.ledger, sids), claim_ts)
    if not shas:
        result["verdict"] = NOOP
        result["reason"] = why
        if args.json:
            print(json.dumps(result))
        else:
            print(f"[worker-code-landing] NOOP: {why}")
        return 0
    result["commits"] = shas
    result["reason"] = why

    if args.dry_run:
        result["verdict"] = NOOP
        result["reason"] += " (dry-run: no worktree, no push)"
        print(json.dumps(result))
        return 0

    # ── 2. Fetch the target ref ──────────────────────────────────────────────
    if not args.no_fetch:
        rc, _, err = _git(repo, "fetch", "--quiet", args.remote,
                          args.target_ref.split("/", 1)[1], timeout=300)
        if rc != 0:
            result["verdict"] = INCONCLUSIVE
            result["reason"] = f"fetch {args.remote} {args.target_ref} failed: {err}"
            print(json.dumps(result))
            return 3

    # ── 3. Detached worktree at the target tip ───────────────────────────────
    wt_dir = tempfile.mkdtemp(prefix="wclg-", dir=tempfile.gettempdir())
    wt = os.path.join(wt_dir, "wt")
    rc, _, err = _git(repo, "-c", "core.longpaths=true", "worktree", "add",
                      "--detach", wt, args.target_ref, timeout=300)
    if rc != 0:
        result["verdict"] = INCONCLUSIVE
        result["reason"] = f"worktree add failed: {err}"
        print(json.dumps(result))
        return 3

    try:
        # ── 4. Cherry-pick, oldest first, never force ────────────────────────
        verdict, detail, tip = _land_commits(repo, wt, args.target_ref, shas)
        result["reason"] = detail
        if verdict == NOOP:  # the target already carries every selected patch ()
            result["verdict"] = NOOP
            print(json.dumps(result))
            return 0
        if verdict != LANDED or tip is None:
            result["verdict"] = verdict
            print(json.dumps(result))
            return 1 if verdict in (CONFLICT,) else 3

        # ── 5. Re-run the unit's own tests on the target base ────────────────
        # Say so when nothing re-ran: the caller's wiring may pass no --test-cmd ().
        result["tests_skipped"] = not (args.test_cmd or args.discriminating_test)
        if args.test_cmd:
            rc, out, err = _run_tests(wt, args.test_cmd, args.test_timeout)
            if rc != 0:
                result["verdict"] = TESTS_RED
                result["reason"] = (f"unit tests red on the {args.target_ref} base "
                                    f"(rc={rc}): {(err or out)[-800:]}")
                print(json.dumps(result))
                return 1

        if args.discriminating_test:
            rel = args.discriminating_test
            # Green with the commits.
            rc, out, err = _run_tests(wt, [sys.executable or "python3", "-m",
                                           "pytest", "-q", rel], args.test_timeout)
            if rc != 0:
                result["verdict"] = DISCRIMINATING_TEST_RED
                result["reason"] = (f"discriminating test {rel} is NOT green with the "
                                    f"commits on the {args.target_ref} base "
                                    f"(rc={rc}): {(err or out)[-800:]}")
                print(json.dumps(result))
                return 1
            # Red when the commits are reverted (mutation proof, guard-1780). Revert the
            # commits as landed here, newest first, so a commit that builds on an earlier
            # one is undone before it (git revert walks a range newest first).
            rc, _, err = _git(wt, "revert", "--no-edit", f"{args.target_ref}..{tip}",
                              timeout=300)
            if rc != 0:
                _git(wt, "revert", "--abort")
                result["verdict"] = INCONCLUSIVE
                result["reason"] = f"revert of the unit commits failed: {err}"
                print(json.dumps(result))
                return 3
            rc, out, err = _run_tests(wt, [sys.executable or "python3", "-m",
                                           "pytest", "-q", rel], args.test_timeout)
            if rc == 0:
                result["verdict"] = DISCRIMINATING_TEST_RED
                result["reason"] = (f"discriminating test {rel} still PASSES with the "
                                    f"commits reverted — it does not discriminate "
                                    f"(guard-1780)")
                print(json.dumps(result))
                return 1
            # Restore the commits for the push: back to the landed tip. Reverting the
            # originals a second time cannot apply, since they are already undone.
            rc, _, err = _git(wt, "reset", "--hard", tip, timeout=300)
            if rc != 0:
                result["verdict"] = INCONCLUSIVE
                result["reason"] = f"restore-revert failed: {err}"
                print(json.dumps(result))
                return 3

        # ── 6. Push, never force ─────────────────────────────────────────────
        ok, detail = _push(repo, wt, args.remote, args.target_ref, tip)
        if not ok:
            result["verdict"] = PUSH_REJECTED
            result["reason"] = detail
            print(json.dumps(result))
            return 1
        result["landed_tip"] = tip

        # ── 7. Containment: the pushed tip must read LANDED ──────────────────
        ok, detail = _containment(repo, tip, args.target_ref, args.remote)
        if not ok:
            result["verdict"] = NOT_LANDED_AFTER_LANDING
            result["reason"] = detail
            print(json.dumps(result))
            return 1

        result["verdict"] = LANDED
        result["reason"] = (f"{tip[:10]} landed on {args.target_ref}; "
                            f"containment verified ({detail})")
        print(json.dumps(result))
        return 0
    finally:
        _git(repo, "-c", "core.longpaths=true", "worktree", "remove", "--force", wt,
             timeout=120)
        shutil.rmtree(wt_dir, ignore_errors=True)


if __name__ == "__main__":
    # Python exits 1 on an exception nothing caught, and 1 is this gate's REFUSAL code: left alone,
    # a bug or a transient fault here would refuse a worker's close with no verdict behind it.
    # Map it to the gate-fault code (guard-5430). SystemExit is not an Exception, so a usage
    # error still exits 2.
    try:
        _code = main()
    except Exception as exc:  # noqa: BLE001 - any fault here is a gate fault, never a verdict
        traceback.print_exc()
        print(json.dumps({"verdict": INCONCLUSIVE,
                          "reason": f"unexpected {type(exc).__name__}: {exc}"[:400]}))
        _code = 3
    sys.exit(_code)
