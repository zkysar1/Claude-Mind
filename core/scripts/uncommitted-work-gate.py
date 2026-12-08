#!/usr/bin/env python3
"""Uncommitted-work gate CLI — thin wrapper around core/scripts/gates/uncommitted_work.py.

PR 7a extracted the decision logic into `gates.uncommitted_work.evaluate()`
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
    suite whether the status write's gate would refuse this close. It prints
    the refusal on stderr and exits 3 if so, else exits 0 printing nothing.
    It never exits 1, which a crash also returns (guard-5430).
"""

import argparse
import json
import os
import sys
from pathlib import Path

from gates.uncommitted_work import evaluate, refusal_body


SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent  # framework repo root

sys.path.insert(0, str(SCRIPT_DIR))
from _paths import agent_dir as _agent_dir, _absolutize  # noqa: E402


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
    args = p.parse_args()

    # Only an explicit flag overrides the gate's own default budget.
    budget = {} if args.scan_budget_s is None else {"scan_budget_s": args.scan_budget_s}
    payload = evaluate(
        goal_id=args.goal_id,
        override=args.override,
        repo_path=Path(args.repo_path),
        world_dir=_resolve_world_dir(),
        agent_name=os.environ.get("MIND_AGENT", "").strip(),
        # BODY_ROLE is read HERE, at the CLI boundary, and passed in — the
        # gate module documents itself as reading no environment variables so
        # it stays safe to call from any daemon thread. --body-role overrides
        # it for tests and for callers that know their own role.
        body_role=args.body_role or os.environ.get("BODY_ROLE", "").strip() or None,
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
