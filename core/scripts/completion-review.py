#!/usr/bin/env python3
"""completion-review.py — the mechanical half of /aspirations-complete-review.

The completion review decides, for an aspiration whose work has run out,
whether it is done. Most of that decision is rules over store reads. Those
rules move here. The judgment stays with the model: whether the motivation
was met, which completed goals are the evidence, how a finding is routed,
and what new goals to write.

  scan           read the aspiration and return ONE route plus the data
                 that route needs:
                   recurring_open        recurring goals, other work left
                   already_processed     functionally complete, stamp set
                   functionally_complete recurring goals, all other work
                                         terminal, not yet stamped
                   work_remains          unfinished goals, not all blocked
                   blockers_fresh        all blocked, one blocked < N hours
                   intent_candidate      all blocked and stale (Phase 7.4):
                                         motivation, completed goals with
                                         their outcomes, the ids to supersede
                                         and the scope's evidence minimum
                   review                no unfinished goals (Phase 7.5):
                                         outstanding-work findings with the
                                         proposed title, priority and
                                         origin_signal, live-store dedup
                                         hits, the motivation or needle, and
                                         the maturity verdict for the case
                                         where the review adds no goal
  emit-learning  after an intent-satisfied closure, build the
                 reasoning-bank entry from the archived record (evidence and
                 superseded counts, categories, scope ratio) and add it.

Read-only except emit-learning. Exit: 0 ok; 1 a read or write failed (the
JSON names it); 2 usage.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

TERMINAL = {"completed", "skipped", "expired", "decomposed", "superseded"}
ABANDONED = {"skipped", "expired"}
CONFIG = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"
MIN_SESSIONS = {"sprint": 1, "project": 2, "initiative": 4}
FOLLOWUP_CAP = 10          # Step 7.5.2b: follow-ups only below 10 completed goals
VELOCITY_DEEPEN = 0.5      # Phase 7.6: still producing learning above this

PARTIAL_RE = re.compile(r"\b(not yet|partial(?:ly)?|remaining|deferred|TODO)\b", re.I)
# Step 7.5.2 signal families: (name, pattern, resolution words that cancel it
# when they appear in the same sentence, priority, title shape).
SIGNALS = (
    ("unresolved_root_cause", r"\b(root cause|caused by|due to)\b", r"\b(fixed|resolved|applied)\b", "HIGH", "unblock"),
    ("unfixed_bug", r"\b(bug|defect|mismatch|incorrect)\b", r"\b(fixed|resolved|patched)\b", "HIGH", "unblock"),
    ("proposed_change", r"(should be changed|needs to be|replace with|\bTODO\b)", r"\b(done|completed)\b", "MEDIUM", "idea"),
    ("explicit_followup", r"\b(follow-up|next step|remaining|outstanding|deferred)\b", None, "MEDIUM", "idea"),
    ("unacted_idea", r"\b(could also|might benefit|worth exploring|opportunity)\b", None, "MEDIUM", "idea"),
    ("unimplemented_action", r"\b(needs|requires|must)\s+(to be|updating|fixing)\b", r"\b(done|completed)\b", "MEDIUM", "idea"),
)
SENTENCE_SPLIT = re.compile(r"(?<=[.;!?])\s+|\n+")


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name>; returns (rc, stdout, stderr)."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
        input=stdin, capture_output=True, text=True, timeout=300,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _json(rc, out):
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _rows(got):
    if isinstance(got, list):
        return [r for r in got if isinstance(r, dict)]
    if isinstance(got, dict):
        for key in ("records", "items", "results", "goals"):
            if isinstance(got.get(key), list):
                return [r for r in got[key] if isinstance(r, dict)]
    return []


def _record(got):
    if isinstance(got, list):
        return got[0] if got and isinstance(got[0], dict) else None
    if isinstance(got, dict):
        for key in ("aspiration", "record", "item"):
            if isinstance(got.get(key), dict):
                return got[key]
        return got if got.get("id") else None
    return None


def _parse_ts(s):
    if not s or not isinstance(s, str):
        return None
    try:
        t = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.replace(tzinfo=None) if t.tzinfo is None else t.astimezone(_dt.timezone.utc).replace(tzinfo=None)


def load_config(path=CONFIG):
    """The intent_satisfaction block. Missing keys raise: the config is the
    single source of truth and the skill aborts rather than guess."""
    import yaml
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    block = cfg["intent_satisfaction"]
    return {"min_blocked_hours": int(block["phase_7_4_min_blocked_hours"]),
            "min_evidence_by_scope": dict(block["min_evidence_by_scope"])}


def read_aspiration(asp_id, source):
    rc, out, err = _run("aspirations-read.sh", "--source", source, "--id", asp_id)
    rec = _record(_json(rc, out))
    if rec is None:
        return None, f"aspirations-read.sh --id {asp_id}: rc={rc} {err.strip()[:200]}"
    return rec, None


def _goal_view(g):
    ver = g.get("verification") or {}
    return {"id": g.get("id"), "title": g.get("title"), "category": g.get("category"),
            "outcomes": list(ver.get("outcomes") or [])}


# ---------------------------------------------------------------------------
# scan
# ---------------------------------------------------------------------------

def route_for(asp, cfg, now):
    goals = [g for g in (asp.get("goals") or []) if isinstance(g, dict)]
    recurring = [g for g in goals if g.get("recurring")]
    non_rec = [g for g in goals if not g.get("recurring")]
    unfinished = [g for g in non_rec if g.get("status") not in TERMINAL]
    base = {"asp_id": asp.get("id"), "title": asp.get("title"),
            "recurring_count": len(recurring), "non_recurring_count": len(non_rec),
            "unfinished_ids": [g.get("id") for g in unfinished]}
    if recurring:
        if unfinished:
            return dict(base, route="recurring_open")
        if asp.get("functionally_complete_at"):
            return dict(base, route="already_processed",
                        functionally_complete_at=asp["functionally_complete_at"])
        return dict(base, route="functionally_complete")
    if unfinished:
        not_blocked = [g.get("id") for g in unfinished if g.get("status") != "blocked"]
        if not_blocked:
            return dict(base, route="work_remains", not_blocked_ids=not_blocked)
        fresh = []
        for g in unfinished:
            since = _parse_ts(g.get("blocked_since"))
            hours = None if since is None else (now - since).total_seconds() / 3600
            if hours is None or hours < cfg["min_blocked_hours"]:
                fresh.append({"id": g.get("id"), "blocked_hours": None if hours is None else round(hours, 1)})
        if fresh:
            return dict(base, route="blockers_fresh", min_blocked_hours=cfg["min_blocked_hours"], fresh=fresh)
        scope = asp.get("scope") or "project"
        completed = [g for g in non_rec if g.get("status") == "completed"]
        return dict(base, route="intent_candidate", motivation=asp.get("motivation"), scope=scope,
                    min_evidence=cfg["min_evidence_by_scope"].get(scope),
                    completed_goals=[_goal_view(g) for g in completed],
                    superseded_goal_ids=[g.get("id") for g in unfinished])
    return dict(base, route="review")


def signals_in(text):
    """Step 7.5.2: signal hits whose sentence carries no resolution word."""
    hits = []
    for sentence in SENTENCE_SPLIT.split(text or ""):
        for name, pat, neg, prio, shape in SIGNALS:
            m = re.search(pat, sentence, re.I)
            if not m:
                continue
            if neg and re.search(neg, sentence, re.I):
                continue
            hits.append({"signal": name, "match": sentence.strip()[:200], "priority": prio, "shape": shape})
    return hits


def _propose(f, asp_id):
    """Steps 7.5.4-7.5.5: the title, priority and origin_signal mapping."""
    if f["type"] == "abandoned_goal":
        return dict(f, proposed_title=f["title"], priority=f.get("priority") or "HIGH",
                    origin_signal=f"parent_aspiration:{asp_id}")
    if f["type"] == "partial_completion":
        return dict(f, proposed_title=f"Idea: Complete {f['title']}", priority="MEDIUM",
                    origin_signal=f"idea:completion-review-{asp_id}")
    if f.get("shape") == "unblock":
        return dict(f, proposed_title=f"Unblock: Fix {f['match']}", priority="HIGH",
                    origin_signal=f"unblock:completion-review-{asp_id}")
    return dict(f, proposed_title=f"Idea: {f['match']}", priority="MEDIUM",
                origin_signal=f"idea:completion-review-{asp_id}")


def findings_for(asp, failures):
    out = []
    asp_id = asp.get("id")
    for g in asp.get("goals") or []:
        if not isinstance(g, dict) or g.get("recurring"):
            continue
        gid, title = g.get("id"), g.get("title") or ""
        if g.get("status") in ABANDONED:
            out.append({"type": "abandoned_goal", "goal_id": gid, "title": title,
                        "description": g.get("description"), "match": title,
                        "priority": g.get("priority") or "HIGH", "category": g.get("category")})
            continue
        if g.get("status") != "completed":
            continue
        rc, raw, err = _run("experience-read.sh", "--goal", gid)
        got = _json(rc, raw)
        if got is None:
            failures.append(f"experience-read.sh --goal {gid}: rc={rc} {err.strip()[:200]}")
            continue
        exps = _rows(got)
        if not exps:
            for outcome in (g.get("verification") or {}).get("outcomes") or []:
                if isinstance(outcome, str) and PARTIAL_RE.search(outcome):
                    out.append({"type": "partial_completion", "goal_id": gid, "title": title,
                                "match": outcome.strip()[:200], "category": g.get("category")})
                    break
            continue
        for exp in exps:
            for hit in signals_in(exp.get("summary") or ""):
                out.append(dict(hit, type=hit["signal"], goal_id=gid, title=title,
                                category=g.get("category"), source_experience=exp.get("id"),
                                content_path=exp.get("content_path")))
    return [_propose(f, asp_id) for f in out]


def dedup(findings, failures):
    """Live-store hits for each finding (any status, ). An exact
    proposed-title match on another goal marks the finding a duplicate; any
    other hit is shown for the model to judge."""
    for f in findings:
        hits, seen = [], set()
        for flag, term in (("--title-contains", f["title"] if f["type"] == "abandoned_goal" else f["match"][:60]),
                           ("--description-contains", f["match"][:60])):
            if not term:
                continue
            rc, raw, err = _run("aspirations-query.sh", flag, term)
            got = _json(rc, raw)
            if got is None:
                failures.append(f"aspirations-query.sh {flag}: rc={rc} {err.strip()[:200]}")
                continue
            for row in _rows(got):
                gid = row.get("goal_id") or row.get("id")
                if gid and gid != f["goal_id"] and gid not in seen:
                    seen.add(gid)
                    hits.append({"goal_id": gid, "asp_id": row.get("asp_id"), "title": row.get("title"),
                                 "status": row.get("status")})
        want = (f["proposed_title"] or "").strip().lower()
        f["dedup_hits"] = hits[:5]
        f["duplicate"] = any((h.get("title") or "").strip().lower() == want for h in hits)
    return findings


def maturity(asp, trajectory):
    """Phase 7.6, for the case where the review adds no goal."""
    scope = asp.get("scope") or "project"
    sessions = asp.get("sessions_active") or 0
    vel = (trajectory or {}).get("current_velocity")
    if isinstance(vel, (int, float)) and vel > VELOCITY_DEEPEN and scope != "sprint":
        verdict = "deepen_velocity"
    elif sessions < MIN_SESSIONS.get(scope, 2) and scope != "sprint":
        verdict = "deepen_sessions"
    elif (trajectory or {}).get("plateau_detected"):
        verdict = "plateau_archive"
    else:
        verdict = "archive"
    return {"verdict": verdict, "scope": scope, "sessions_active": sessions,
            "min_sessions": MIN_SESSIONS.get(scope, 2), "current_velocity": vel,
            "plateau_detected": bool((trajectory or {}).get("plateau_detected")),
            "inflection_points": (trajectory or {}).get("inflection_points") or []}


def scan(asp_id, source="world", now=None, cfg=None):
    now = now or _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    failures = []
    asp, err = read_aspiration(asp_id, source)
    if asp is None:
        return {"asp_id": asp_id, "route": None, "failures": [err]}
    cfg = cfg or load_config()
    res = route_for(asp, cfg, now)
    if res["route"] == "review":
        completed = [g for g in asp.get("goals") or [] if isinstance(g, dict) and g.get("status") == "completed"]
        needle = (asp.get("supply_evidence") or {}).get("needle")
        found = dedup(findings_for(asp, failures), failures)
        rc, raw, terr = _run("aspiration-trajectory.sh", asp_id)
        traj = _json(rc, raw)
        if traj is None:
            failures.append(f"aspiration-trajectory.sh {asp_id}: rc={rc} {terr.strip()[:200]}")
        res.update(
            motivation=asp.get("motivation"), needle=needle,
            completed_count=len(completed), followups_allowed=len(completed) < FOLLOWUP_CAP,
            completed_goals=[_goal_view(g) for g in completed],
            findings=[f for f in found if not f["duplicate"]],
            duplicates=[{"goal_id": f["goal_id"], "proposed_title": f["proposed_title"],
                         "dedup_hits": f["dedup_hits"]} for f in found if f["duplicate"]],
            maturity_if_no_new_goals=maturity(asp, traj) if traj is not None else None)
    res["failures"] = failures
    return res


# ---------------------------------------------------------------------------
# emit-learning
# ---------------------------------------------------------------------------

def learning_entry(asp):
    intent = asp.get("intent_satisfaction") or {}
    goals = [g for g in asp.get("goals") or [] if isinstance(g, dict)]
    ev_ids = set(intent.get("evidence_goal_ids") or [])
    sup_ids = set(intent.get("superseded_goal_ids") or [])
    if not ev_ids:
        return None
    ev = [g for g in goals if g.get("id") in ev_ids]
    sup = [g for g in goals if g.get("id") in sup_ids]
    ev_cat = Counter(g["category"] for g in ev if g.get("category"))
    sup_cat = Counter(g["category"] for g in sup if g.get("category"))
    total = len(goals) or 1
    scope = asp.get("scope") or "project"
    motivation = asp.get("motivation") or ""
    content = (
        f"Aspiration '{asp.get('title')}' ({scope}) closed via intent satisfaction.\n"
        f"Motivation: {motivation}\n\n"
        f"Evidence: {len(ev)} completed goals ({len(ev) / total * 100:.0f}% of planned)\n"
        f"  Categories: {dict(ev_cat)}\n"
        f"Superseded: {len(sup)} goals mooted by aspiration outcome\n"
        f"  Categories: {dict(sup_cat)}\n\n"
        f"Effective/planned scope ratio: {len(ev)} / {len(goals)}\n\n"
        f"Rationale: {intent.get('rationale') or ''}\n")
    tags = ["intent-satisfaction", "meta-strategy", scope]
    for cat in ev_cat:
        if cat not in tags:
            tags.append(cat)
    return {"type": "success", "title": f"Intent satisfaction pattern: {motivation[:40]}",
            "category": "meta-strategy", "content": content, "applies_to": "any",
            "when_to_use": {"conditions": ["When an aspiration with similar motivation shape has trailing blocked goals"],
                            "category": ""},
            "tags": tags}


def emit_learning(asp_id, source="world", dry_run=False):
    asp, err = read_aspiration(asp_id, source)
    if asp is None:
        return {"asp_id": asp_id, "written": False, "failures": [err]}
    entry = learning_entry(asp)
    if entry is None:
        return {"asp_id": asp_id, "written": False,
                "failures": [f"{asp_id} has no intent_satisfaction evidence: not an intent-satisfied closure"]}
    if dry_run:
        return {"asp_id": asp_id, "written": False, "entry": entry, "failures": []}
    rc, out, werr = _run("reasoning-bank-add.sh", stdin=json.dumps(entry))
    if rc != 0:
        return {"asp_id": asp_id, "written": False, "entry": entry,
                "failures": [f"reasoning-bank-add.sh: rc={rc} {werr.strip()[:200]}"]}
    return {"asp_id": asp_id, "written": True, "entry": entry, "store_output": out.strip()[:300], "failures": []}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("asp_id")
    s.add_argument("--source", default="world", choices=("world", "agent"))
    e = sub.add_parser("emit-learning")
    e.add_argument("asp_id")
    e.add_argument("--source", default="world", choices=("world", "agent"))
    e.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "scan":
        try:
            res = scan(a.asp_id, a.source)
        except (KeyError, OSError, ValueError, TypeError) as exc:
            print(json.dumps({"asp_id": a.asp_id, "route": None,
                              "failures": [f"intent_satisfaction config unreadable: {exc!r}"]}))
            return 1
    else:
        res = emit_learning(a.asp_id, a.source, a.dry_run)
    print(json.dumps(res, indent=2, default=str))
    return 1 if res.get("failures") else 0


if __name__ == "__main__":
    sys.exit(main())
