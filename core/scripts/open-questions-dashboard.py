#!/usr/bin/env python3
"""open-questions-dashboard.py — /open-questions' scan and render phases.

Phases 2, 3, 3.5 and 4 of /open-questions are reads, a fixed classifier and a
fixed layout. They move here. Priming (Phase 1) and re-checking each
"Decisions Needed" row's premise against current state (guard-1066) stay with
the model.

  build [--no-refresh]
      Reads, in this order:
        owncloud-pull.sh --all-agents --only pending-questions.yaml
                                     best-effort mirror refresh (skipped with
                                     --no-refresh); a failure is reported as
                                     `refresh`, never as a failure, and the
                                     dashboard reads whatever mirrors exist
        pending-questions-read.sh --all-agents --status pending
        aspirations-query.sh --goal-field participants user --full
        aspirations-read.sh --archive   open user goals in archived aspirations
        goal-selector.sh blocked
      User goals keep only open statuses, drop any goal that carries a pending
      question (it is listed once, under Pending Questions), and fall into one
      bucket each: A "Decisions Needed" when gates/user_leg_scope.is_decision_like
      says so, else B "Actions Needed" when user_leg_scope is set or the goal's
      only participant is the user, else C "Reviewer / Improvement Work".

Output: JSON {pending_questions, decisions, actions, reviewer, blocked,
refresh, failures, text}. `decisions` is bucket A in full, the rows whose
premises the model re-checks; `text` is the dashboard as Phase 4 draws it.
Exit: 0 ok; 1 a read failed (`failures` says which; the dashboard still draws
from what was read); 2 usage.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580
from gates.user_leg_scope import is_decision_like  # noqa: E402

CLOSED = ("completed", "skipped", "expired")
PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
ACTION_ROWS = 15
QUESTION_WIDTH = 100
TITLE_WIDTH = 50
# The five sections Phase 4 draws, in its order. Any other reason goal-selector
# reports is counted on one line so the section rows add up to the total.
BLOCKED_SECTIONS = ("infrastructure", "dependency", "deferred", "hypothesis_gate", "explicit_status")


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> through bash, from the project root."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv], input=stdin,
        capture_output=True, text=True, timeout=600, cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _read_json(name, *argv, failures, label):
    rc, out, err = _run(name, *argv)
    if rc != 0:
        failures.append({"read": label, "rc": rc, "stderr": (err or "").strip()[-300:]})
        return None
    try:
        return json.loads(out or "null")
    except ValueError as e:
        failures.append({"read": label, "error": f"unparseable JSON: {e}"})
        return None


def _trunc(text, width):
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[: width - 3] + "..."


def _cell(value):
    return str(value if value not in (None, "") else "-").replace("|", "/")


def _goal_id(g):
    return g.get("goal_id") or g.get("id") or ""


def _user_goals(live, archive, carriers):
    """Open user-participant goals from both reads, carriers dropped, ids unique."""
    rows, seen = [], set()

    def add(g, asp_id):
        gid = _goal_id(g)
        if not gid or gid in seen or gid in carriers:
            return
        if g.get("status") in CLOSED or "user" not in (g.get("participants") or []):
            return
        seen.add(gid)
        rows.append({
            "goal_id": gid, "aspiration_id": asp_id or "-",
            "title": g.get("title") or "", "user_leg_scope": g.get("user_leg_scope"),
            "participants": list(g.get("participants") or []),
            "priority": g.get("priority") or "-", "status": g.get("status") or "-",
        })

    for g in live or []:
        if isinstance(g, dict) and not g.get("disposition"):
            add(g, g.get("asp_id") or g.get("aspiration_id"))
    for asp in archive or []:
        if isinstance(asp, dict):
            for g in asp.get("goals") or []:
                if isinstance(g, dict):
                    add(g, asp.get("id"))
    return rows


def _classify(goals):
    a, b, c = [], [], []
    for g in goals:
        if is_decision_like(user_leg_scope=g["user_leg_scope"], title=g["title"]):
            a.append(g)
        elif g["user_leg_scope"] or g["participants"] == ["user"]:
            b.append(g)
        else:
            c.append(g)
    return a, b, c


def _goal_table(rows, full_title):
    out = ["| Goal | Aspiration | Title | Scope | Priority | Status |", "|---|---|---|---|---|---|"]
    for g in rows:
        title = g["title"] if full_title else _trunc(g["title"], 80)
        scope = g["user_leg_scope"] or ("unscoped (title-match)" if full_title else "unscoped")
        out.append("| " + " | ".join(_cell(v) for v in (
            g["goal_id"], g["aspiration_id"], title, scope, g["priority"], g["status"])) + " |")
    return out


def _render(questions, a, b, c, blocked):
    L = ["═══ OPEN ITEMS ════════════════════════════════", ""]
    agents = sorted({q.get("agent") or "(unknown)" for q in questions})
    if questions:
        L.append(f"## Pending Questions ({len(questions)} across {len(agents)} agents)")
        for agent in agents:
            mine = [q for q in questions if (q.get("agent") or "(unknown)") == agent]
            L += ["", f"### {agent} ({len(mine)})",
                  "| ID | Date | Question | Default Action |", "|---|---|---|---|"]
            for q in mine:
                L.append("| " + " | ".join(_cell(v) for v in (
                    q.get("id"), q.get("created") or q.get("date"),
                    _trunc(q.get("question"), QUESTION_WIDTH), q.get("default_action"))) + " |")
        L.append("")
    total_goals = len(a) + len(b) + len(c)
    if total_goals:
        L.append(f"## User Goals ({total_goals})")
        if a:
            L += ["", f"### Decisions Needed ({len(a)})"] + _goal_table(a, True)
        if b:
            ranked = sorted(b, key=lambda g: (PRIORITY_RANK.get(str(g["priority"]).upper(), 3), g["goal_id"]))
            L += ["", f"### Actions Needed ({len(b)})"] + _goal_table(ranked[:ACTION_ROWS], False)
            if len(b) > ACTION_ROWS:
                rest = ranked[ACTION_ROWS:]
                L.append(f"... plus {len(rest)} more action goals (IDs: {', '.join(g['goal_id'] for g in rest)})")
        if c:
            by_asp = {}
            for g in c:
                by_asp.setdefault(g["aspiration_id"], []).append(g["goal_id"])
            L += ["", f"### Reviewer / Improvement Work ({len(c)} goals — collapsed by spec)",
                  f"{len(c)} agent-led improvement goals carry you as reviewer only.",
                  "IDs: " + "; ".join(f"{asp}: {', '.join(ids)}" for asp, ids in sorted(by_asp.items()))]
            unscoped = sum(1 for g in c if not g["user_leg_scope"])
            if unscoped:
                L.append(f"({unscoped} of these declare no user_leg_scope — candidates for scope "
                         "backfill or participant drop via the reclaim-routed-work lane P.)")
        L.append("")
    rows = blocked.get("blocked_goals") or []
    by_reason = blocked.get("by_reason") or {}
    summary = blocked.get("summary") or {}
    total_blocked = summary.get("total_blocked", len(rows))
    if rows:
        L.append(f"## Blocked Goals ({total_blocked} of {summary.get('total_active_goals', '?')} active goals)")

        def section(reason):
            return [r for r in rows if r.get("block_reason") == reason]

        def title(r):
            return _trunc(r.get("title"), TITLE_WIDTH)

        inf = section("infrastructure")
        if inf:
            L += ["", f"### Infrastructure ({len(inf)})", "| Goal | Aspiration | Title | Blocked By |", "|---|---|---|---|"]
            L += ["| " + " | ".join(_cell(v) for v in (r.get("goal_id"), r.get("aspiration_id"), title(r), r.get("block_detail"))) + " |" for r in inf]
        dep = section("dependency")
        if dep:
            dr = by_reason.get("dependency") or {}
            heads = [r for r in dep if r.get("chain_position") == "head"] or dep
            downstream = dr.get("downstream_count", len(dep) - len(heads))
            L += ["", f"### Dependency Chain ({dr.get('head_count', len(heads))} heads, {downstream} downstream)",
                  "| Goal | Aspiration | Title | Waiting On |", "|---|---|---|---|"]
            L += ["| " + " | ".join(_cell(v) for v in (
                r.get("goal_id"), r.get("aspiration_id"), title(r),
                ", ".join(r.get("unmet_deps") or []) or r.get("block_detail"))) + " |" for r in heads]
            if downstream:
                L.append(f"... plus {downstream} downstream goals in dependency chains")
        dfr = section("deferred")
        if dfr:
            L += ["", f"### Deferred ({len(dfr)})", "| Goal | Aspiration | Title | Until | Reason |", "|---|---|---|---|---|"]
            L += ["| " + " | ".join(_cell(v) for v in (
                r.get("goal_id"), r.get("aspiration_id"), title(r), r.get("deferred_until"),
                _trunc(r.get("block_detail"), QUESTION_WIDTH))) + " |" for r in dfr]
        hyp = section("hypothesis_gate")
        if hyp:
            L += ["", f"### Hypothesis Gate ({len(hyp)})", "| Goal | Aspiration | Title | Not Before |", "|---|---|---|---|"]
            L += ["| " + " | ".join(_cell(v) for v in (r.get("goal_id"), r.get("aspiration_id"), title(r), r.get("block_detail"))) + " |" for r in hyp]
        exp = section("explicit_status")
        if exp:
            L += ["", f"### Explicitly Blocked ({len(exp)})", "| Goal | Aspiration | Title | Reason |", "|---|---|---|---|"]
            L += ["| " + " | ".join(_cell(v) for v in (r.get("goal_id"), r.get("aspiration_id"), title(r), r.get("block_detail"))) + " |" for r in exp]
        other = {}
        for r in rows:
            reason = r.get("block_reason") or "unknown"
            if reason not in BLOCKED_SECTIONS:
                other[reason] = other.get(reason, 0) + 1
        if other:
            L += ["", "Other reasons (counted, not listed): "
                  + ", ".join(f"{k} {v}" for k, v in sorted(other.items(), key=lambda kv: (-kv[1], kv[0])))]
        L.append("")
    if not (questions or total_goals or rows):
        L += ["Nothing requires your attention. All questions answered, no user goals open, no blocked goals.", ""]
    L += ["───────────────────────────────────────────────",
          f"Summary: {len(questions)} pending questions across {len(agents)} agents, {total_goals} user goals "
          f"({len(a)} decisions needed), {total_blocked if rows else 0} blocked goals",
          "═══════════════════════════════════════════════"]
    return "\n".join(L)


def build(refresh=True):
    failures = []
    refresh_state = "skipped"
    if refresh:
        rc, _out, err = _run("owncloud-pull.sh", "--all-agents", "--only", "pending-questions.yaml")
        refresh_state = "ok" if rc == 0 else f"failed rc={rc}: {(err or '').strip()[-200:]}"
    questions = _read_json("pending-questions-read.sh", "--all-agents", "--status", "pending",
                           failures=failures, label="pending-questions") or []
    questions = [q for q in questions if isinstance(q, dict)]
    carriers = {q.get("carrier_goal") for q in questions if q.get("carrier_goal")}
    live = _read_json("aspirations-query.sh", "--goal-field", "participants", "user", "--full",
                      failures=failures, label="user-goals")
    archive = _read_json("aspirations-read.sh", "--archive", failures=failures, label="archive")
    a, b, c = _classify(_user_goals(live, archive, carriers))
    blocked = _read_json("goal-selector.sh", "blocked", failures=failures, label="blocked") or {}
    return {
        "pending_questions": questions, "decisions": a, "actions": b, "reviewer": c,
        "blocked": {"total": (blocked.get("summary") or {}).get("total_blocked", 0),
                    "by_reason": {k: v.get("count", 0) for k, v in (blocked.get("by_reason") or {}).items()
                                  if isinstance(v, dict)}},
        "refresh": refresh_state, "failures": failures,
        "text": _render(questions, a, b, c, blocked),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog="open-questions-dashboard.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("build")
    p.add_argument("--no-refresh", action="store_true")
    args = ap.parse_args(argv)
    out = build(refresh=not args.no_refresh)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if out["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
