#!/usr/bin/env python3
"""Uncommitted-work gate CLI — thin wrapper around core/scripts/gates/uncommitted_work.py.

PR 7a (g-115-17097) extracted the decision logic into `gates.uncommitted_work.evaluate()`
so the daemon writer endpoints can import it directly (skip the
~300ms subprocess startup per add-goal call). This script preserves
the legacy argv shape, JSON-payload shape, and exit codes — subprocess
callers in aspirations.py and elsewhere are unchanged.

Rationale and scope (unchanged from the pre-extraction file):

    The orphan-code audit on 2026-05-07 (coord msg-20260507-065332-system-4790)
    found ~20 dirty framework files in the framework repo plus a 5-day-stale
    a product repo's llm_service.py with 5 source goals all
    status=completed in the world queue but never shipped to git.

    world/conventions/post-execution.md says "commit and push after every
    framework change," but no enforcement gate ensures that happens BEFORE the
    goal closes. This gate is the chokepoint — invoked from
    aspirations.py cmd_update_goal at field=='status' and value=='completed',
    it scans the framework repo for dirty framework-code patterns and blocks
    the close unless --override "<reason>" is passed (audit-logged).

Scope (v1): framework repo only. Cross-repo orphans are NOT detected;
    that requires a separate cross-repo scan or per-repo manifest.

--pre-pass (g-115-13103): iteration-close do_verify asks before the domain
    suite whether the status write's gate would refuse this close, with the
    --override it will pass. It prints the refusal on stderr and exits 3 if so,
    else exits 0 printing nothing, and it writes no audit row. It never exits 1,
    which a crash also returns (guard-5430).

--worker-own (g-115-17097): iteration-close do_verify asks, for a WORKER Body's
    close that is about to skip the status write's gate on an override (the auto
    reason of a completed deep or drained close, or the closer's own, g-306-718),
    whether the unit left uncommitted the framework files it wrote since its claim.
    --override is the closer's text: it sets aside the files it names, no others.
    Exit 3 with the refusal on stderr; else 0, silent on a clean pass, with one
    NOTE line when it could not check.
"""

import argparse
import importlib.util
import json
import os
import sys
from datetime import timezone
from pathlib import Path
from typing import List

from gates.uncommitted_work import (evaluate, files_named_in, refusal_body,
                                    worker_unit_dirty)


SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent  # framework repo root

sys.path.insert(0, str(SCRIPT_DIR))
from _paths import agent_dir as _agent_dir, _absolutize, enumerate_agent_confs  # noqa: E402
from _gate_log import log as _gate_log  # noqa: E402

WORKER_OWN_GATE_ID = "worker-close-uncommitted-gate"
WORKER_OWN_CALLER = "iteration-close.sh do_verify (worker close)"
# The edit log every agent writes beside its session dir (domain-suite-gate's constant).
EDITS_LEDGER = "uncommitted-edits.jsonl"


def _read_local_paths_conf(agent_name: str) -> dict:
    conf = _agent_dir(agent_name) / "local-paths.conf"
    out = {}
    if not conf.is_file():
        return out
    for line in conf.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _resolve_world_dir():
    """Resolve WORLD_DIR for override-ledger writes: the MIND_WORLD env var
    first, then WORLD_PATH in the agent's local-paths.conf, else None (no
    ledger write).

    The env var comes first because every other world resolver reads it
    first (_paths._resolve_tier). Reading only the conf sent the override rows
    of hermetic tests, which point MIND_WORLD at a tmp world but bind a real
    agent, into the live ledger: 2,114 such rows by 2026-12-06."""
    env = os.environ.get("MIND_WORLD", "").strip()
    if env:
        return _absolutize(env)
    agent = os.environ.get("MIND_AGENT", "").strip()
    if not agent:
        return None
    conf = _read_local_paths_conf(agent)
    wp = conf.get("WORLD_PATH")
    return Path(wp) if wp else None


def _load_domain_suite_gate():
    """domain-suite-gate.py, whose claim-record and session readers this mode shares."""
    spec = importlib.util.spec_from_file_location("_dsg_for_uncommitted_gate",
                                                  SCRIPT_DIR / "domain-suite-gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _peer_edit_ledgers(self_agent: str) -> List[Path]:
    """Every OTHER agent's edit log on this box ().

    worker_unit_dirty reads only the ledger it is given, so on a checkout shared
    with other agents a file a co-resident session wrote can land in `own` by
    mtime alone (relay of g-374-16872). This enumerates every agent dir's
    session/uncommitted-edits.jsonl except the closing agent's own, and returns
    the ones that exist. Fail-open: an unresolvable agent dir contributes
    nothing, never an error."""
    out: List[Path] = []
    try:
        confs = enumerate_agent_confs()
    except Exception:  # noqa: BLE001 — enumeration is best-effort; empty is fail-open
        return out
    for conf in confs:
        try:
            name = conf.parent.name
            if name == self_agent:
                continue
            p = conf.parent / "session" / EDITS_LEDGER
            if p.is_file():
                out.append(p)
        except Exception:  # noqa: BLE001
            continue
    return out


def _not_checked(goal_id: str, why: str) -> int:
    print("uncommitted-work-gate: NOTE: " + goal_id + " worker close NOT checked for uncommitted "
          "work: " + why + " (fail-open)", file=sys.stderr)
    _gate_log(WORKER_OWN_GATE_ID, "fail_open", caller=WORKER_OWN_CALLER, gate_error=why,
              extra={"goal_id": goal_id})
    return 0


def _worker_own(args) -> int:
    """--worker-own (): did this WORKER unit leave framework files uncommitted?

    The window opens at the goal's current claim (`claimed_at`, read as UTC), not at the earlier
    of `started` and `claimed_at` as the domain-suite gate's does. That gate runs a suite when
    its window is wide; this one REFUSES, and a window reaching back before this claim charges an
    earlier unit's leftovers on this Body's disk to this close (guard-4349). A record with no
    `claimed_at` (an agent-queue goal never claims, rb-10907) is not checked, and says so —
    with one exception (g-378-18161): `claimed_at` is POPPED by terminal-status writes (the
    claim-clearing invariant), so a RETRIED close of a goal whose first close attempt already
    landed the status write reads claimed_at=None while the unit's real start (`started`, which
    survives every terminal write) still bounds the window. Falling back to `started` then is not
    the guard-4349 hazard: a non-recurring goal's `started` IS this unit's start, and recurring
    goals never reach this gate (iteration-close.sh skips them). Only when BOTH are unreadable —
    a record gone or never started — is there no window to check. With --drain (a close by the
    completed-not-closed drain, g-375-146) the unit's sessions are the claim's alone, as in the
    domain-suite gate: the closer ran none of the unit, so its own writes are a peer's. Only a
    refusal and a check that could not run log a firing: one append can cost seconds.
    """
    goal = args.goal_id
    try:
        dsg = _load_domain_suite_gate()
        rec = None if args.since else dsg.claim_record(goal, args.source)
        since = dsg._parse_iso(args.since or (rec or {}).get("claimed_at"))
        if since is None and not args.since:
            # : terminal-status writes pop claimed_at but never started; a retried
            # close of an already-terminal goal has no claim time but does have this unit's
            # start, which bounds the same window the claim would have.
            since = dsg._parse_iso((rec or {}).get("started"))
        if since is None:
            # One reason per door, so the next fail-open is read from this line ().
            if args.since:
                why = "no claim time: --since is not a readable time"
            elif rec is None:
                why = "no claim time: no goal record was returned for it (not found, or the read failed)"
            else:
                why = "no claim time: its goal record carries no readable claimed_at or started"
            return _not_checked(goal, why)
        since = since.replace(tzinfo=timezone.utc)
        sids = dsg.unit_sessions(rec, drained=args.drain) | {s.strip() for s in (args.sid or []) if s.strip()}
        self_agent = os.environ.get("MIND_AGENT", "").strip()
        # Co-resident agents' edit logs beside this unit's own (): a file
        # another agent's session wrote is set aside as peer/unattributed instead of
        # charging this close on a shared checkout.
        peer_ledgers = _peer_edit_ledgers(self_agent) if self_agent else []
        res = worker_unit_dirty(Path(args.repo_path), since.timestamp(), sids,
                                dsg.edits_ledger(self_agent), ledgers=peer_ledgers)
    except Exception as e:  # noqa: BLE001 — the check could not run; the close keeps its old reason
        return _not_checked(goal, type(e).__name__ + ": " + str(e)[:200])
    stamp = since.strftime("%Y-%m-%dT%H:%M:%S")
    own, peer = res["own"], res["peer"]
    if peer:
        print("uncommitted-work-gate: NOTE: " + goal + ": " + str(len(peer)) + " framework file(s) "
              "written since its claim were last written by another session, so they are not "
              "counted as this unit's: " + ", ".join(peer[:10]), file=sys.stderr)
    unattributed = res.get("unattributed", [])
    if unattributed:
        print("uncommitted-work-gate: NOTE: " + goal + ": " + str(len(unattributed))
              + " framework file(s) written since its claim carry no attributable writer "
              "(a Bash-recorder row with an empty goal_id or a candidates key), so they are "
              "not counted as this unit's: " + ", ".join(unattributed[:10]), file=sys.stderr)
    named = files_named_in(args.override, own) if args.override else set()
    if named:
        own = [f for f in own if f not in named]
        print("uncommitted-work-gate: NOTE: " + goal + ": " + str(len(named)) + " file(s) this unit "
              "wrote are uncommitted and named by the override, so they are set aside: "
              + ", ".join(sorted(named)[:10]), file=sys.stderr)
    if not own:
        return 0
    # Composed outside the fail-open handler, by concatenation; a failure while composing it
    # still refuses (guard-3803).
    try:
        lines = ["uncommitted-work-gate: REFUSED: " + goal + " is a worker close"
                 + (" (a drained close: the unit's sessions are the claim's, not the closer's)"
                    if args.drain else "")
                 + ", and " + str(len(own)) + " framework file(s) written since its claim ("
                 + stamp + "Z) are not committed:"]
        lines += ["  " + f for f in own[:20]]
        if len(own) > 20:
            lines.append("  ... and " + str(len(own) - 20) + " more")
        if args.override:
            lines.append("The override does not name them, and an override covers only the files it "
                         "names (g-306-718).")
        lines += ["A worker close assumes worker-loop Phase 3.8 committed this unit's files and "
                  "pushed its carrier ref; it did not.",
                  "Remedy: commit them (git add <the files>; git commit), push the carrier "
                  "(bash core/scripts/iteration-push.sh --push-worker-ref), then re-run this close.",
                  "If a file above is another session's work in this tree, or is not meant to land, "
                  "name that file in --override-uncommitted and say whose it is (guard-7750).",
                  "Never commit such a file as \"wip\" to get past this check: the carrier takes it to main. "
                  "If nobody works on it here, park it: bash core/scripts/park-change.sh " + goal
                  + " <file>... saves the change as a patch and puts the file back."]
    except Exception as e:  # noqa: BLE001 — the message failed, never the refusal
        lines = ["uncommitted-work-gate: REFUSED: " + goal + " (" + str(len(own))
                 + " uncommitted framework file(s); message failed: " + repr(e) + ")"]
    print("\n".join(lines), file=sys.stderr)
    _gate_log(WORKER_OWN_GATE_ID, "block", caller=WORKER_OWN_CALLER, trigger_matched=", ".join(own),
              extra={"goal_id": goal, "own": len(own), "peer": len(peer), "older": len(res["older"]),
                     "unattributed": len(unattributed), "since": stamp})
    return 3


def main() -> int:
    p = argparse.ArgumentParser(
        description="Pre-completion gate: refuses goal close when framework "
                    "code is uncommitted. Outputs JSON {would_block, "
                    "dirty_framework_files, repo_path}.",
    )
    p.add_argument("--goal-id", required=True,
                   help="Goal ID being closed (for audit-log correlation).")
    p.add_argument("--override", default=None,
                   help="Justification for bypassing the gate. When set, the "
                        "gate exits 0 even if dirty files exist, and appends "
                        "an audit record to world/uncommitted-work-overrides.jsonl.")
    p.add_argument("--repo-path", default=str(PROJECT_ROOT),
                   help="Path to the repo to scan (default: framework repo).")
    p.add_argument("--output", choices=["json", "human"], default="json",
                   help="Output format (default: json).")
    p.add_argument("--body-role", default=None,
                   help="reducer|worker. Defaults to $BODY_ROLE. Only a "
                        "reducer is blocked for committed-but-unpushed "
                        "framework files: a worker Body does not push by "
                        "contract (g-306-233).")
    p.add_argument("--pre-pass", action="store_true",
                   help="iteration-close's check before the domain suite "
                        "(g-115-13103): exit 3 with the refusal on stderr, else 0.")
    p.add_argument("--scan-budget-s", type=float, default=None,
                   help="Wall-clock cap in seconds on the cross-repo scan "
                        "(g-115-14780). Default: the budget a close gets inside "
                        "the daemon, so a pre-pass predicts the daemon's verdict. "
                        "0 = unbounded, for a full census.")
    p.add_argument("--body-sid", default=None,
                   help="Session id of the CLOSING Body (default: $MIND_SID). With "
                        "--override: the closing Body's started_at (read from "
                        "sessions/<sid>/body-manifest.yaml) tests an attribution claim "
                        "(g-378-18695). Distinct from --worker-own's repeatable --sid.")
    p.add_argument("--worker-own", action="store_true",
                   help="iteration-close's check for a WORKER Body's close that skips the "
                        "status write's gate on an override (g-115-17097): exit 3 with the "
                        "refusal on stderr when framework files this unit wrote since its claim "
                        "are uncommitted and --override does not name them, else 0.")
    p.add_argument("--drain", action="store_true",
                   help="With --worker-own: a close by the completed-not-closed drain, whose "
                        "closer ran none of the unit; the unit's sessions are the claim's alone.")
    p.add_argument("--source", choices=["world", "agent"], default="world",
                   help="With --worker-own: the queue holding the goal (default world).")
    p.add_argument("--since", default=None,
                   help="With --worker-own: ISO UTC time to open the window at, instead of "
                        "the goal's claimed_at (for tests).")
    p.add_argument("--sid", action="append", default=None,
                   help="With --worker-own: a session id to count as this unit's, beside "
                        "the closing session and the claim's (repeatable; for tests).")
    args = p.parse_args()

    if args.worker_own:
        return _worker_own(args)

    # Only an explicit flag overrides the gate's own default budget.
    budget = {} if args.scan_budget_s is None else {"scan_budget_s": args.scan_budget_s}
    payload = evaluate(
        goal_id=args.goal_id,
        override=args.override,
        repo_path=Path(args.repo_path),
        world_dir=_resolve_world_dir(),
        agent_name=os.environ.get("MIND_AGENT", "").strip(),
        # : the CLOSING Body's sid, read HERE at the CLI boundary
        # (the gate module reads no environment variables). --body-sid overrides
        # for tests; $MIND_SID is injected into every Bash tool call.
        sid=(args.body_sid or os.environ.get("MIND_SID", "").strip() or None),
        # BODY_ROLE is read HERE, at the CLI boundary, and passed in — the
        # gate module documents itself as reading no environment variables so
        # it stays safe to call from any daemon thread. --body-role overrides
        # it for tests and for callers that know their own role.
        body_role=args.body_role or os.environ.get("BODY_ROLE", "").strip() or None,
        # The early pass asks; the status write decides and writes the audit row.
        dry_run=args.pre_pass,
        **budget,
    )

    if args.pre_pass:
        if not payload["would_block"]:
            return 0
        try:
            body = refusal_body(args.goal_id, payload)
            lines = [f"uncommitted-work-gate: {body['verdict']}"]
            for kind, items in body["blocking"].items():
                shown = list(items)[:10] if isinstance(items, (list, dict)) else [items]
                lines.append(f"  {kind}: " + ", ".join(str(i) for i in shown))
            lines += [f"  {r}" for r in body["remedy"]]
        except Exception as e:  # noqa: BLE001 — the message failed, never the refusal (guard-3803)
            lines = [f"uncommitted-work-gate: REFUSED: {args.goal_id} "
                     f"({len(payload['dirty_framework_files'])} dirty framework file(s); "
                     f"message failed: {e})"]
        print("\n".join(lines), file=sys.stderr)
        return 3

    if args.output == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if payload["would_block"]:
            if payload["dirty_framework_files"]:
                print(f"BLOCKED: {len(payload['dirty_framework_files'])} dirty framework file(s):")
                for f in payload["dirty_framework_files"]:
                    print(f"  {f}")
            if payload.get("delivery_would_block"):
                # Named explicitly because the remedy DIFFERS from the dirty
                # case: these files are committed, so `git status` is clean and
                # committing again does nothing. The fix is `git push`.
                print(f"BLOCKED: {len(payload['undelivered_framework_files'])} framework "
                      f"file(s) committed but NOT pushed to upstream (remedy: git push):")
                for f in payload["undelivered_framework_files"]:
                    print(f"  {f}")
        elif payload["dirty_framework_files"] and payload["override_applied"]:
            print(f"OVERRIDE: {len(payload['dirty_framework_files'])} dirty file(s) bypassed: "
                  f"{payload['override_applied']!r}")
        else:
            print("CLEAN: no dirty framework code")

    return 1 if payload["would_block"] else 0


if __name__ == "__main__":
    sys.exit(main())
