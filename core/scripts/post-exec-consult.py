#!/usr/bin/env python3
"""Phase 4.1's post-execution consultation in one call (execute digest, Phase 4.1).

After every executed goal the model worked out, by hand, which guardrail contexts
apply and ran the checks:

  involved_infrastructure  goal.skill in agents/<agent>/infra-health.yaml skill_mapping
                           (with or without the leading "/"), or goal.category in its
                           category_mapping
  involved_testing         goal.category contains "test", or the title has the word
                           "test" or "testing"
  consult                  guardrail-check.sh --context <ctx> --limit 25 --outcome <o>
                           --phase post-execution --type both, once per applicable
                           context. --type both also counts reasoning-bank matches
                           (verify-learning PU2 expects it on both calls).
  error check              with --remote-call (the goal deployed or called a remote
                           service, success or failure): infra-health.sh error-check,
                           the error-response rule's ONE check for the goal, after a
                           45 s wait when the goal failed, because alerts arrive late.
                           --no-wait skips it when the alerts are already in hand.

The SKILL and the digest had drifted on the contexts: the SKILL ran infrastructure
and testing, the digest (the copy that runs after a compaction) infrastructure only
(rationale/times-active-two-surface-split.md). This runs both, from one place.

Everything that is judgement stays with the model: reading each matched rule and
deciding whether it was violated (never running an action_hint, rationale/
guardrail-hint-loop.md), reading the error check's output, which has no fixed
format, and the 4.1a-e protocol. So this returns no severity and sets no
guardrail_found_issues.

When infra-health.yaml cannot be read, involved_infrastructure is null and the
infrastructure consult runs anyway, so an unreadable mapping never skips it.

With --anticipation it also reports Phase 3.96's entry for the goal under
"anticipation", read through anticipated-failures.py's read_entry, the store and
lookup anticipated-failures-read.sh uses: state "open" (an entry whose outcome is
null, with the entry), "scored" (its outcome is already set), "none", or "unread"
with the error. "none" only when the read raised nothing and its reader printed no
warning, so an unreadable store never reads as no entry. It is read before the goal,
so the rc 1 output carries it too, and it never adds to errors or changes the exit
code. Without the flag the output is unchanged.

With --post-execution it also reports Phase 4.2's gate under "post_execution", the same
test and loader as Phase 4.2's line (test -f $WORLD_DIR/conventions/post-execution.md,
then load-conventions.sh post-execution only when it exists):
  {"exists": true, "path": "<path to Read>"}   the loader printed it (not yet in context)
  {"exists": true, "path": null}               the loader printed nothing (in context)
  {"exists": false}                            the world resolves and has no such file
  {"exists": null, "error": "<why>"}           the world dir does not resolve, the file
                                               could not be checked, or the loader failed,
                                               timed out, or printed nothing only after
                                               context-reads.py's 10 s self-exit could
                                               have cut it short: run Phase 4.2's line
"exists": false never stands for an unread world. Like the anticipation read, it is read
before the goal, rides the rc 1 output, and never adds to errors or changes the exit code.

Exit 0; 1 when the goal record cannot be read; 2 on bad arguments; 3 when a
guardrail check or the error check could not run (listed under errors).
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

LIMIT = 25
WAIT_S = 45
# context-reads.py (behind load-conventions.sh) ends itself at 10 s with exit 0 and no
# output, so a silent check that took this long may have been cut short.
SILENT_SLOW_S = 9
LOADER_TIMEOUT_S = 30
TEST_WORD = re.compile(r"\btest(?:ing)?\b", re.IGNORECASE)


def _run(script: str, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


def load_goal(goal_id: str, run=None) -> tuple[dict | None, str | None]:
    """(record, None), or (None, why). The per-goal query is union-only, so a
    re-homed goal's superseded stub is dropped before counting matches."""
    run = run or _run
    try:
        proc = run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
        recs = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else None
    except Exception as exc:  # noqa: BLE001 - reported, never read as "no goal"
        return None, f"aspirations-query.sh failed: {exc}"
    if not isinstance(recs, list):
        return None, f"aspirations-query.sh gave no record list (rc {getattr(proc, 'returncode', '?')})"
    live = [r for r in recs if isinstance(r, dict) and r.get("status") != "superseded"]
    if len(live) != 1:
        return None, f"{len(live)} live records match {goal_id}"
    return live[0], None


def load_mappings(path: Path) -> tuple[dict | None, str | None]:
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - reported as unknown, never as "not infra"
        return None, f"{path}: {exc}"
    if not isinstance(data, dict):
        return None, f"{path}: not a mapping"
    return data, None


def _as_list(raw) -> list:
    if raw is None:
        return []
    return [str(x) for x in raw] if isinstance(raw, list) else [str(raw)]


def classify(goal: dict, mappings: dict | None) -> dict:
    skill = str(goal.get("skill") or "")
    category = str(goal.get("category") or "")
    title = str(goal.get("title") or "")
    involved_testing = "test" in category.lower() or bool(TEST_WORD.search(title))
    if mappings is None:
        return {"involved_infrastructure": None, "components": [],
                "involved_testing": involved_testing}
    skills = mappings.get("skill_mapping") or {}
    cats = mappings.get("category_mapping") or {}
    comps: list = []
    hit = False
    if skill:
        key = skill.lstrip("/")
        for k in (key, skill, "/" + key):
            if isinstance(skills, dict) and k in skills:
                hit = True
                comps += _as_list(skills[k])
                break
    if category and isinstance(cats, dict) and category in cats:
        hit = True
        comps += _as_list(cats[category])
    return {"involved_infrastructure": hit, "components": sorted(set(comps)),
            "involved_testing": involved_testing}


def consult(context: str, outcome: str, run=None) -> tuple[dict | None, str | None]:
    run = run or _run
    try:
        proc = run("guardrail-check.sh", "--context", context, "--limit", str(LIMIT),
                   "--outcome", outcome, "--phase", "post-execution", "--type", "both")
    except Exception as exc:  # noqa: BLE001
        return None, f"guardrail-check.sh --context {context}: {exc}"
    if proc.returncode != 0:
        return None, f"guardrail-check.sh --context {context} exited {proc.returncode}: {proc.stderr.strip()[-300:]}"
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        return None, (f"guardrail-check.sh --context {context}: unparseable output "
                      f"({len(proc.stdout)} bytes)")
    keep = {k: out.get(k) for k in ("matched_count", "returned_count", "truncated", "matched")
            if k in out}
    return keep, None


def error_check(outcome: str, no_wait: bool, run=None, sleep=time.sleep) -> tuple[dict, str | None]:
    run = run or _run
    waited = 0
    if outcome == "failed" and not no_wait:
        sleep(WAIT_S)
        waited = WAIT_S
    try:
        proc = run("infra-health.sh", "error-check")
    except Exception as exc:  # noqa: BLE001
        return {"ran": False, "waited_s": waited}, f"infra-health.sh error-check: {exc}"
    res = {"ran": True, "waited_s": waited, "rc": proc.returncode,
           "output": (proc.stdout + proc.stderr).strip()}
    return res, (None if proc.returncode in (0, 1) else
                 f"infra-health.sh error-check exited {proc.returncode}")


def read_anticipation(goal_id: str, store=None, reader=None) -> dict:
    """Phase 3.96's entry for goal_id; store None = the bound agent's store."""
    buf = io.StringIO()
    try:
        if reader is None:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "anticipated_failures", SCRIPT_DIR / "anticipated-failures.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            reader = mod.read_entry
        with contextlib.redirect_stderr(buf):
            rec = reader(goal_id, store)
    except Exception as exc:  # noqa: BLE001 - reported as unread, never as "none"
        sys.stderr.write(buf.getvalue())
        return {"state": "unread", "error": f"{type(exc).__name__}: {exc}"}
    warned = buf.getvalue()
    sys.stderr.write(warned)
    if rec is None:
        if warned.strip():  # a skipped or recovered line may have held the entry
            return {"state": "unread", "error": "store reader warned: " + warned.strip()[-300:]}
        return {"state": "none"}
    modes = rec.get("anticipated")
    return {"state": "open" if rec.get("outcome") is None else "scored",
            "modes": len(modes) if isinstance(modes, list) else None, "entry": rec}


def read_post_execution(world_dir, run=None, clock=time.monotonic) -> dict:
    """Phase 4.2's gate; world_dir None = the world did not resolve."""
    run = run or _run
    if not world_dir:
        return {"exists": None, "error": "WORLD_DIR does not resolve"}
    try:
        world = Path(world_dir)
        if not world.is_dir():
            return {"exists": None, "error": f"WORLD_DIR {world_dir} is not a directory"}
        if not (world / "conventions" / "post-execution.md").is_file():
            return {"exists": False}
    except OSError as exc:
        return {"exists": None, "error": f"{type(exc).__name__}: {exc}"}
    start = clock()
    try:
        proc = run("load-conventions.sh", "post-execution", timeout=LOADER_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - reported as unknown, never as "no convention"
        return {"exists": None, "error": f"load-conventions.sh post-execution: {exc}"}
    took = clock() - start
    paths = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if proc.returncode != 0:
        return {"exists": None, "error": (f"load-conventions.sh post-execution exited "
                                          f"{proc.returncode}: {(proc.stderr or '').strip()[-300:]}")}
    if len(paths) > 1:
        return {"exists": None, "error": "load-conventions.sh post-execution printed "
                                         f"{len(paths)} paths"}
    if not paths and took >= SILENT_SLOW_S:
        return {"exists": None, "error": (f"load-conventions.sh post-execution printed nothing "
                                          f"after {took:.0f}s (it may have been cut short)")}
    return {"exists": True, "path": paths[0] if paths else None}


def _world_dir():
    from _paths import WORLD_DIR
    return WORLD_DIR


def build(goal: dict, mappings, mappings_error, outcome, remote_call, no_wait,
          run=None, sleep=time.sleep) -> dict:
    cls = classify(goal, mappings)
    result = {"goal_id": goal.get("id"), **cls, "guardrails": {}, "errors": []}
    if mappings_error:
        result["infra_health_error"] = mappings_error
    contexts = []
    if cls["involved_infrastructure"] is not False:
        contexts.append("infrastructure")
    if cls["involved_testing"]:
        contexts.append("testing")
    for ctx in contexts:
        out, err = consult(ctx, outcome, run)
        if err:
            result["errors"].append(err)
        else:
            result["guardrails"][ctx] = out
    if remote_call:
        res, err = error_check(outcome, no_wait, run, sleep)
        result["error_check"] = res
        if err:
            result["errors"].append(err)
    else:
        result["error_check"] = {"ran": False}
    result["protocol_fires_if"] = ("a matched rule was violated, the error check shows an alert, "
                                   "or the goal failed and involved_infrastructure is true")
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--outcome", required=True, choices=["succeeded", "failed", "any"])
    ap.add_argument("--remote-call", action="store_true",
                    help="the goal deployed or called a remote service: run the error check")
    ap.add_argument("--no-wait", action="store_true",
                    help="skip the 45 s wait before the error check on a failed goal")
    ap.add_argument("--goal-json", help="read the goal from this file (test seam)")
    ap.add_argument("--infra-health", help="infra-health.yaml path (default: the agent's)")
    ap.add_argument("--anticipation", action="store_true",
                    help="also report the goal's Phase 3.96 anticipation entry")
    ap.add_argument("--anticipation-store",
                    help="anticipated-failures.jsonl path (test seam; implies --anticipation)")
    ap.add_argument("--post-execution", action="store_true",
                    help="also report Phase 4.2's post-execution convention gate")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    antic = (read_anticipation(args.goal, args.anticipation_store)
             if args.anticipation or args.anticipation_store else None)
    post = None
    if args.post_execution:
        try:
            post = read_post_execution(_world_dir())
        except Exception as exc:  # noqa: BLE001 - never stops the consult, never reads as false
            post = {"exists": None, "error": f"{type(exc).__name__}: {exc}"}
    if args.goal_json:
        try:
            goal, err = json.loads(Path(args.goal_json).read_text(encoding="utf-8")), None
        except Exception as exc:  # noqa: BLE001
            goal, err = None, f"{args.goal_json}: {exc}"
    else:
        goal, err = load_goal(args.goal)
    if goal is None:
        out = {"goal_id": args.goal, "error": err}
        if antic is not None:
            out["anticipation"] = antic
        if post is not None:
            out["post_execution"] = post
        print(json.dumps(out, indent=2))
        return 1
    if args.infra_health:
        ih = Path(args.infra_health)
    else:
        from _paths import AGENT_DIR
        ih = Path(AGENT_DIR or ".") / "infra-health.yaml"
    mappings, merr = load_mappings(ih)
    result = build(goal, mappings, merr, args.outcome, args.remote_call, args.no_wait)
    if antic is not None:
        result["anticipation"] = antic
    if post is not None:
        result["post_execution"] = post
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 3 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
