#!/usr/bin/env python3
"""curriculum-gate-run.py — the /curriculum-gates skill as a script.

The skill was prose the model walked on every consolidate, evolve and
curriculum-cadence pass: evaluate the gates, print them, and when every gate
passed, read the self-escalation store and walk the guard-33 state machine to
decide whether to promote, defer, or register a new confirmation request. Every
branch is a rule over script output, so this script takes them. The model keeps
only the notification: when a request is registered, the script returns the
subject and body and the model sends them through the notification forged
skill, as before.

THE GUARD-33 INVARIANT (MUST NOT weaken). A curriculum promotion unlocks gated
capabilities and can reverse a resolved self.md decision, so the agent may not
self-authorize it. `curriculum-promote.sh` is called in exactly one place:
when the newest escalation record for THIS graduation (escalation_type
`curriculum-graduation`, action containing `-> <to_stage>`) has status
`confirmed`, which only the domain inbox-poll skill sets, from the user's
emailed YES. Protocol: world/conventions/self-escalation-confirmation.md.

The state machine, newest matching record first:
  confirmed       -> promote, log the promotion to the evolution log (with the
                     confirming correlation id), and queue a sensory_buffer
                     observation naming the capabilities now on (fail-open)
  awaiting_reply  -> defer; the request is out, do not re-send
  denied          -> defer; never promote, never re-ask (the user re-opens by
                     removing the record)
  none/timed_out  -> register a new request with the world's
                     self-escalation-register.sh and return the notification;
                     when the world has not wired that script, defer
                     (fail-closed, never a direct promote)

One tightening over the prose: when the escalation store exists but cannot be
listed, the prose read `[]` and registered a fresh request (a duplicate email);
this script defers and exits 1 instead. Neither path ever promotes.

The store is <agent dir>/session/pending-escalations.yaml, resolved through
`_paths.AGENT_DIR` (the prose built `$PROJECT_ROOT/agents/$MIND_AGENT`, which
ignores AGENTS_PARENT_DIR and the MIND_AGENT_DIR seam).

Output: one JSON object on stdout with `verdict`, the display `lines`, the
evaluate result, and `notify` (category, subject, message) when a request was
registered. Exit 0 when every step it attempted succeeded; 1 when a read or a
write failed (the verdict says which, and nothing was promoted unless it says
promoted); 2 on a usage error.

--lines prints each entry of `lines` first, one per line (the gate table and
the verdict sentence the skill used to echo by hand), then the same JSON on one
line. Exit codes are the same. A verdict with no lines (read_failed before the
table) prints only the JSON.

--dry-run walks the same machine but neither promotes, logs, queues nor
registers; it reports what it would do. (curriculum-evaluate.sh itself still
refreshes the stored gate_status, as it always has.)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

ESC_TYPE = "curriculum-graduation"
REGISTER = "self-escalation-register.sh"
LISTER = "pending_escalations.py"


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> and return (rc, stdout, stderr)."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
        input=stdin, capture_output=True, text=True, timeout=300,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _run_cmd(cmd, stdin=None):
    """Run an arbitrary argv (world scripts); returns (rc, stdout, stderr)."""
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                       timeout=300, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _paths():
    """(world dir, escalation store) — or (None, None) when unresolvable."""
    try:
        import _paths as P  # noqa: E402
    except (Exception, SystemExit):
        return None, None
    world = Path(P.WORLD_DIR) if getattr(P, "WORLD_DIR", None) else None
    agent = Path(P.AGENT_DIR) if getattr(P, "AGENT_DIR", None) else None
    return world, (agent / "session" / "pending-escalations.yaml" if agent else None)


def _json(rc, out):
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def list_escalations(world, store):
    """The store's records; [] when the store is absent. Raises RuntimeError when unreadable."""
    if store is None or not store.exists():
        return []
    lister = world / "scripts" / LISTER if world else None
    if lister is None or not lister.exists():
        raise RuntimeError(f"{store} exists but {LISTER} is not in the world's scripts")
    rc, out, err = _run_cmd([sys.executable, str(lister), "list", "--path", str(store)])
    got = _json(rc, out)
    if not isinstance(got, list):
        raise RuntimeError(f"{LISTER} list exited {rc}: {err.strip()[:200]}")
    return [r for r in got if isinstance(r, dict)]


def latest_for(records, to_stage):
    """The newest record for THIS graduation (matched on type and `-> to_stage`)."""
    token = "-> " + str(to_stage)
    hits = [r for r in records
            if r.get("escalation_type") == ESC_TYPE and token in str(r.get("action", ""))]
    hits.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return hits[0] if hits else None


def notify_payload(action_text, to_stage, reg):
    message = (
        f"I'd like to {action_text}.\n\n"
        f"This unlocks the capabilities gated behind {to_stage} (self-edits, "
        f"forge-skill, parallelism per curriculum.yaml) and may reverse a prior "
        f"resolved self.md decision.\n\n"
        f"Reply YES to approve or NO to deny.\n\n"
        f"{reg.get('body_correlation_line', '')}"
    )
    return {"category": "decision-needed", "subject": reg.get("outbound_subject", ""),
            "message": message}


def _gate_lines(ev):
    lines = [f"Curriculum gate evaluation for stage: {ev.get('stage_name') or ev.get('current_stage')}"]
    for g in ev.get("gates") or []:
        lines.append(f"  {g.get('id')}: {'PASS' if g.get('passed') else 'FAIL'} "
                     f"(current: {g.get('current_value')}) — {g.get('description', '')}")
    lines.append(f"Gates passed: {ev.get('gates_passed_count', 0)}/{ev.get('gates_total', 0)}")
    return lines


def run(dry_run=False, now=None):
    now = now or _dt.datetime.now()
    today = now.strftime("%Y-%m-%d")
    res = {"verdict": None, "lines": [], "failures": [], "dry_run": dry_run}

    rc, out, err = _run("curriculum-evaluate.sh")
    ev = _json(rc, out)
    if not isinstance(ev, dict) or ev.get("error"):
        res["verdict"] = "read_failed"
        res["failures"].append(f"curriculum-evaluate.sh: rc {rc} {(ev or {}).get('error') or err.strip()[:200]}")
        return res
    res["evaluate"] = ev
    if ev.get("configured") is False:
        res["verdict"] = "not_configured"
        res["lines"].append("Curriculum: Not configured — skipping gate evaluation.")
        return res
    if ev.get("terminal_stage"):
        res["verdict"] = "terminal"
        res["lines"].append("Curriculum: At terminal stage — all capabilities unlocked.")
        return res
    res["lines"] += _gate_lines(ev)

    if not ev.get("all_passed"):
        res["verdict"] = "not_ready"
        res["lines"].append(f"Curriculum: {ev.get('gates_passed_count', 0)}/{ev.get('gates_total', 0)} "
                            f"gates passed -- promotion not yet available.")
        res["lines"].append("Remaining gates:")
        for g in ev.get("gates") or []:
            if not g.get("passed"):
                res["lines"].append(f"  {g.get('id')}: {g.get('description', '')}, "
                                    f"currently at {g.get('current_value')}")
        return res

    from_stage = ev.get("current_stage")
    rc, out, err = _run("curriculum-status.sh")
    before = _json(rc, out)
    if not isinstance(before, dict) or before.get("error"):
        res["verdict"] = "read_failed"
        res["failures"].append(f"curriculum-status.sh: rc {rc} {err.strip()[:200]}")
        return res
    to_stage = before.get("next_stage") or ev.get("next_stage")
    if not to_stage:
        res["verdict"] = "no_next_stage"
        res["lines"].append("Curriculum: all gates passed but no next stage resolved -- nothing to promote.")
        return res
    action_text = f"graduate curriculum {from_stage} -> {to_stage}"
    res.update(from_stage=from_stage, to_stage=to_stage, action=action_text)

    world, store = _paths()
    try:
        latest = latest_for(list_escalations(world, store), to_stage)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        res["verdict"] = "read_failed"
        res["failures"].append(f"escalation store: {exc}")
        res["lines"].append(f"Curriculum: gates passed for {to_stage} but the escalation store could "
                            f"not be read -- promotion DEFERRED, no new request sent (guard-33).")
        return res
    status = (latest or {}).get("status")
    cid = (latest or {}).get("correlation_id")

    if status == "confirmed":
        return _promote(res, before, cid, today, dry_run)
    if status == "awaiting_reply":
        res["verdict"] = "awaiting_reply"
        res["lines"].append(f"Curriculum: promotion {from_stage} -> {to_stage} awaiting user YES/NO "
                            f"({cid}) -- deferring (guard-33). Not promoting.")
        return res
    if status == "denied":
        res["verdict"] = "denied"
        res["lines"].append(f"Curriculum: promotion {from_stage} -> {to_stage} was DENIED by user "
                            f"({cid}) -- not promoting, not re-escalating (guard-33).")
        return res

    register = world / "scripts" / REGISTER if world else None
    if register is None or not register.exists():
        res["verdict"] = "transport_missing"
        res["lines"].append(f"Curriculum: gates passed for {to_stage} but self-escalation transport is "
                            f"not wired in this world -- promotion DEFERRED (guard-33 fail-closed). "
                            f"No self-authorization.")
        return res
    if dry_run:
        res["verdict"] = "would_register"
        res["lines"].append(f"Curriculum: gates passed for {to_stage}; would register a guard-33 "
                            f"confirmation request ({status or 'never asked'}).")
        return res
    rc, out, err = _run_cmd([BASH, register.as_posix(), "--action", action_text,
                             "--escalation-type", ESC_TYPE,
                             "--session", os.environ.get("MIND_SID", "")])
    reg = _json(rc, out)
    if not isinstance(reg, dict) or not reg.get("correlation_id"):
        res["verdict"] = "register_failed"
        res["failures"].append(f"{REGISTER}: rc {rc} {err.strip()[:200]}")
        res["lines"].append(f"Curriculum: gates passed for {to_stage} but the confirmation request "
                            f"could not be registered -- promotion DEFERRED (guard-33).")
        return res
    res["verdict"] = "registered"
    res["correlation_id"] = reg["correlation_id"]
    res["notify"] = notify_payload(action_text, to_stage, reg)
    res["lines"].append(f"Curriculum: gates passed for {to_stage}; registered a guard-33 confirmation "
                        f"request ({reg['correlation_id']}). Promotion DEFERRED until YES "
                        f"(autonomous mode never blocks).")
    return res


def _promote(res, before, cid, today, dry_run):
    """The ONLY call site of curriculum-promote.sh (guard-33 confirmed branch)."""
    if dry_run:
        res["verdict"] = "would_promote"
        res["lines"].append(f"Curriculum: confirmed ({cid}); would promote "
                            f"{res['from_stage']} -> {res['to_stage']}.")
        return res
    rc, out, err = _run("curriculum-promote.sh")
    pr = _json(rc, out)
    if not isinstance(pr, dict):
        res["verdict"] = "promote_failed"
        res["failures"].append(f"curriculum-promote.sh: rc {rc} {err.strip()[:200]}")
        return res
    if not pr.get("promoted"):
        res["verdict"] = "promote_blocked"
        res["lines"].append(f"Curriculum: confirmed but promotion blocked -- {pr.get('reason')}")
        return res
    res["verdict"] = "promoted"
    res["promotion"] = pr
    res["lines"].append(f"CURRICULUM PROMOTION (guard-33 confirmed {cid}): "
                        f"{pr.get('from_name')} -> {pr.get('to_name')}")

    rc, out, _err = _run("curriculum-status.sh")
    after = _json(rc, out) or {}
    old_u, new_u = before.get("unlocks") or {}, after.get("unlocks") or {}
    changed = sorted(k for k in set(old_u) | set(new_u) if bool(old_u.get(k)) != bool(new_u.get(k)))
    if changed:
        res["lines"].append("New unlocks:")
        res["lines"] += [f"  {k}: now {'enabled' if new_u.get(k) else 'disabled'}" for k in changed]

    entry = {"date": today, "event": "curriculum_promotion",
             "details": (f"Promoted from {pr.get('from_stage')} ({pr.get('from_name')}) to "
                         f"{pr.get('to_stage')} ({pr.get('to_name')}) -- guard-33 confirmed {cid}"),
             "trigger_reason": "curriculum-gates evaluation (autonomous, email-confirmed)"}
    rc, _out, err = _run("evolution-log-append.sh", stdin=json.dumps(entry))
    if rc != 0:
        res["failures"].append(f"evolution-log-append.sh: rc {rc} {err.strip()[:200]}")

    on = [k for k, v in (pr.get("unlocks") or {}).items() if v is True]
    if on:
        obs = (f"Promoted from {pr.get('from_stage')} ({pr.get('from_name')}) to {pr.get('to_stage')} "
               f"({pr.get('to_name')}) on {today} (guard-33 confirmed {cid}). Capabilities now active: "
               + ", ".join(on) + ". " + str(after.get("stage_description") or "")).strip()
        item = {"source_goal": "curriculum-gates-promotion", "observation": obs,
                "encoding_score": 0.0,
                "scores": {"novelty": 0.8, "outcome_impact": 0.7, "surprise": 0.2,
                           "goal_relevance": 0.8, "repetition_strength": 0.1},
                "target_article": None, "replay_priority": "goal_completions"}
        rc, _out, err = _run("wm-append.sh", "sensory_buffer", stdin=json.dumps(item))
        if rc != 0:  # fail-open: the evolution-log entry is the durable record
            res["warnings"] = [f"wm-append.sh sensory_buffer: rc {rc} {err.strip()[:200]}"]
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="walk the state machine without promoting, logging, queuing or registering")
    ap.add_argument("--lines", action="store_true",
                    help="print each entry of `lines` first, then the same JSON on one line")
    args = ap.parse_args(argv)
    res = run(dry_run=args.dry_run)
    if args.lines:
        for line in res["lines"]:
            print(line)
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    return 1 if res["failures"] or res["verdict"] in {"read_failed", "promote_failed",
                                                       "register_failed"} else 0


if __name__ == "__main__":
    sys.exit(main())
