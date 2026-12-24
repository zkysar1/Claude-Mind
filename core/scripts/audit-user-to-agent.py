#!/usr/bin/env python3
"""Audit pass -- lane P of the reclaim duty: re-derive every goal carrying 'user'.

Two lanes over every non-terminal goal whose participants INCLUDE "user", in
world/aspirations.jsonl and in each agent's <agent>/aspirations.jsonl:

  PROMOTE  participants == ["user"]      "should the AGENT be involved?"
           Runs capability-gate.py on title+description. A match means the
           goal should have been [agent, user] at creation. With --apply,
           promotes via aspirations.py update-goal and logs to
           world/audit-user-to-agent.jsonl. Adding the agent is safe, so
           this lane may mutate.

  DROP     "user" alongside others       "is the USER still needed?"
           Joins the goal's declared `user_leg_scope` against the scopes
           granted in world/conventions/capability-routing.md
           "## Standing User Grants". A covered scope means the user's leg
           is already standing-approved and "user" can come off. REPORTS
           ONLY -- removing the human is a one-way door inside the loop, and
           the field it depends on is populated on a minority of goals.
           A scope no table row covers is also joined against ACTIVE guardrails in the
           coordination and capability-routing categories, but only through the explicit
           "Retires ... user_leg_scope tokens" clause (g-115-6654): verdict
           `guardrail-grant`, a REVIEW that never recommends a drop.

  An owner question filed as a goal (pending-questions-add.sh) is tagged and given
  its own verdict, `question`, before any grant join: its user leg IS the owner's
  answer, so a grant match would recommend dropping the very person being asked.

Why the second lane exists (measured 2026-07-29 on the live world queue):
the promote lane's exact `participants == ["user"]` predicate had a live
candidate set of ZERO -- one goal in the fleet matched it, and that goal was
a deliberate park the audit correctly refuses to touch. The other 28
user-carrying goals were all ["agent", "user"] and structurally invisible.
Correct routing caused the blindness: capability-before-user.md tells the
fleet to file [agent, user] whenever both legs are real, so the creation-time
gate's success produced exactly the population the audit-time tool could not
see. The creation-time advisory (gates/user_leg_scope.py) has always tested
`"user" in participants`; only this half was narrower.

`user_leg_scope` is the join key, and that was always its purpose -- the
creation-time advisory says so verbatim: "Standing-grant matching will fall
back to prose recognition." This is that matching, done as an exact join
between two vocabularies that already existed and had never been connected.

Dry-run by default -- prints the plan without mutating.

Part (1) of g-243-02 (plan: curious-sparking-simon.md). Pairs with the
--evidence flag in capability-gate.py (same goal, Part 2, already shipped).
Drop lane serves .claude/rules/reclaim-routed-work.md lane P.

Usage:
  py -3 core/scripts/audit-user-to-agent.py            # dry-run, both lanes
  py -3 core/scripts/audit-user-to-agent.py --apply    # apply PROMOTE only
  py -3 core/scripts/audit-user-to-agent.py --output json
  py -3 core/scripts/audit-user-to-agent.py --limit 5  # first 5 promotables
"""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent
GATE_PY = SCRIPT_DIR / "capability-gate.py"
ASP_PY = SCRIPT_DIR / "aspirations.py"

sys.path.insert(0, str(SCRIPT_DIR))
from _fileops import locked_append_jsonl  # noqa: E402
from _paths import agent_dir as _agent_dir, enumerate_agent_confs  # noqa: E402
# SSOT for the scope vocabulary — never copy the set. The same module backs the
# creation-time advisory in the daemon (aspirations_write.py: add_goal, add and
# update_goal), so audit time and creation time cannot drift apart.
from gates.user_leg_scope import VALID_USER_LEG_SCOPES  # noqa: E402
# SSOT for "is this goal an owner question": the reader, the closer, the digest and the
# defer join all recognise one through this predicate ().
import _pending_question_goal as pqg  # noqa: E402
# SSOT for deliberate user routing (): this audit and precheck-eval's
# user-goals lane share ONE definition (_deliberate_user_routing.py) so they cannot
# drift — the lane once flagged owner-kept goals the audit declined.
from _deliberate_user_routing import is_deliberate_user_goal  # noqa: E402
# Receipt ledger for actions taken under a standing grant (--record-drop writes it).
import grant_use  # noqa: E402


def _world_dir_for(agent: str) -> Path:
    """Resolve WORLD_PATH from <agent>/local-paths.conf.

    Routes the value through `_path_helpers.absolutize` so a drive-letter
    path is absolutized correctly on POSIX-flavored Python (g-115-733).
    Plain Path(value) returns a relative PosixPath under that flavor.
    """
    conf = _agent_dir(agent) / "local-paths.conf"
    if not conf.is_file():
        return None
    for line in conf.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == "WORLD_PATH":
            from _path_helpers import absolutize
            return absolutize(v.strip().strip('"').strip("'"), PROJECT_ROOT)
    return None


def _discover_agents() -> list:
    """Every directory that owns a local-paths.conf is an agent."""
    out = []
    for conf in enumerate_agent_confs():
        out.append(conf.parent.name)
    return out


def _load_jsonl(path: Path) -> list:
    if not path.is_file():
        return []
    recs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            recs.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return recs


def _find_user_participant_goals(source_label: str, asp_path: Path) -> list:
    """Return every non-terminal goal whose participants INCLUDE 'user'.

    Shape-tagged, nothing silently dropped. Each candidate:
    {source, aspiration_id, goal, file_path, shape, deliberate, question}.

    `shape` is "user-only" (participants == ['user']) or "agent-user"
    ('user' alongside others). The distinction decides which lane runs:
    user-only asks "should the agent be involved?" (promote); agent-user
    asks "is the user still needed?" (drop) — a different question with a
    much higher evidence bar, because dropping the human is a one-way door
    inside the loop while adding the agent is not.

    WHY "include" and not "== ['user']" (measured 2026-07-29, live world
    queue): the exact-match predicate this replaces had a live candidate set
    of ZERO. One goal in the entire fleet matched it -- g-314-01, a
    deliberate park -- which the `deliberate` guard below then excluded, so
    the auditor was structurally incapable of returning a candidate. The
    other 28 user-carrying goals were all ['agent', 'user'] and invisible to
    it. The creation-time advisory (gates/user_leg_scope.py) has always
    tested `"user" in participants`; only the audit-time half was narrower.
    The gate's own success caused the blindness: capability-before-user.md
    tells the fleet to file [agent, user] whenever both legs are real, so
    correct routing produces exactly the population the auditor could not
    see.
    """
    out = []
    for asp in _load_jsonl(asp_path):
        if asp.get("status") in ("archived", "retired", "completed"):
            continue
        for g in (asp.get("goals") or []):
            parts = g.get("participants")
            if not isinstance(parts, list):
                continue
            norm = [str(p).strip().lower() for p in parts]
            if "user" not in norm:
                continue
            if g.get("status") not in ("pending", "blocked"):
                continue
            # Deliberate user routing is REPORTED, not skipped. The audit
            # targets accidental agent-side drift (user wrongly attached AT
            # CREATION), not goals the user explicitly directed:
            # origin_signal == "user_directive" marks a deliberate choice
            # (e.g. the participants:[user] park signal --  :
            # "DO-NOT-TOUCH: park is participants:[user] ONLY ... Reversal =
            # the user edits participants"). Acting on it would violate the
            # directive. ( audit run, 2026-06-09: caught the
            # felt-sense-checkin "lane" keyword false-positive on .)
            #
            # It is tagged rather than `continue`d because a silent skip is
            # indistinguishable from a clean sweep -- the exact failure this
            # whole audit lane exists to correct. A tagged record shows up in
            # the count and states why it was left alone.
            # Predicate lives in _deliberate_user_routing.py () so
            # precheck-eval's user-goals lane honors the same routing.
            deliberate = is_deliberate_user_goal(g)
            # An owner question filed as a goal (pending-questions-add.sh) is tagged, never
            # skipped, for the reason `deliberate` is: a silent skip reads as a clean sweep.
            # It always carries ['agent', 'user'], so it lands in the drop lane, where the
            # grant join cannot answer it -- the user leg IS the owner's answer (
            # u3d). is_question_goal wants the origin AND the writer's description marker,
            # so a follow-up that only shares the origin stays an ordinary goal.
            question = pqg.is_question_goal(g)
            out.append({
                "source": source_label,
                "aspiration_id": asp.get("id"),
                "goal": g,
                "file_path": str(asp_path),
                "shape": "user-only" if norm == ["user"] else "agent-user",
                "deliberate": deliberate,
                "question": question,
            })
    return out


_GRANT_ROW = re.compile(r"^\|\s*(grant-[0-9]+)\s*\|(.+)$")


def _scope_head(cell: str) -> str:
    """The DECLARATIVE head of a grant's scope cell.

    Grant scope cells open with the granted scope and then qualify it at
    length -- conditions, carve-outs, history, and clauses that name actions
    the grant explicitly does NOT cover. Matching enum tokens against the
    whole cell therefore inverts meaning on real rows: grant-008's body says
    "PROVIDED the commit is verified" (a precondition, not a grant of
    `commit`), and grant-009's says "anything needing NEW credentials ...
    still routes to user" (an explicit REFUSAL). A whole-cell scan reads
    both as grants.

    Cutting at the first period keeps only the declarative lead. The cut is
    deliberately crude and under-matches -- an abbreviation ("incl.") ends
    the head early. That bias is the safe one: a missed match leaves a goal
    routed to the user exactly as it is today, while a false match would
    recommend removing the human. This is the same false-positive class the
    capability gate's tuning history warns about, met with the one predicate
    that cannot silently over-fire.
    """
    return cell.split(".", 1)[0]


_RETIRES_ANCHOR = re.compile(
    r"retires\b[^.\n]{0,80}?`?user_leg_scope`?\s*\**\s*tokens?\b\**", re.I)
_RETIRES_TOKEN = re.compile(r"(?:\s|,|\*|and\b|the\b)*`([a-z0-9-]+)`")


def _retired_scopes(cell: str) -> list:
    """Canonical scope tokens a grant DECLARES it retires, anywhere in its cell.

    The declaration reads "tokens" or the singular "token": a one-scope grant is
    written in the singular, and such a row stayed `unkeyed` until g-115-3894.

    `.claude/rules/reclaim-routed-work.md` rule 4 asks grant authors to name the
    specific `user_leg_scope` token a grant invalidates, in machine-findable
    terms. Authors did exactly that -- and `_scope_head` could not see it,
    because the clause sits past the first period. So grants written to spec
    landed in `unkeyed` and every goal they covered reported "matches no
    standing grant". Measured 2026-08-29 on the live table (g-115-349):
    grant-013 and grant-014 both carry the clause; g-368-12, g-115-6477 and
    g-335-1233 were being reported as ungranted against it.

    This is NOT the whole-cell token scan `_scope_head` rightly refuses. The
    match is anchored on an explicit labeled declaration, and only the run of
    backticked tokens IMMEDIATELY following that anchor is consumed -- a
    carve-out sentence elsewhere in the cell cannot key the grant. That is
    guard-4883's requirement (role-aware predicate, never `text CONTAINS
    token`) applied to the grants table.

    Non-canonical tokens are dropped: a grant may retire vocabulary that is not
    in VALID_USER_LEG_SCOPES (grant-014 retires `approve-and-merge-pr`, which no
    goal can carry), and only canonical tokens can ever join a goal.

    Keying a grant here does NOT recommend dropping the human leg. These grants
    continue past their head, so `_parse_standing_grants` records them as
    QUALIFIED and `_assess_user_leg` returns `grant-qualified` -- surface and
    review, never auto-drop (guard-5470).
    """
    a = _RETIRES_ANCHOR.search(cell)
    if not a:
        return []
    out, pos = [], a.end()
    while True:
        m = _RETIRES_TOKEN.match(cell, pos)
        if not m:
            break
        if m.group(1) in VALID_USER_LEG_SCOPES:
            out.append(m.group(1))
        pos = m.end()
    return sorted(set(out))


def _parse_standing_grants(world_dir: Path) -> dict:
    """Parse `## Standing User Grants` into {scope_token: [grant_id, ...]}.

    Returns {"by_scope": {...}, "unkeyed": [(grant_id, head)], "error": str|None}.

    `unkeyed` is a first-class result, not a leftover: a grant whose head
    uses none of the VALID_USER_LEG_SCOPES vocabulary can never be matched
    by a goal's `user_leg_scope`, so the permission it carries is invisible
    to this audit no matter how many goals it ought to free. Surfacing it
    tells the reader which row to reword -- the machine-findable-terms
    requirement of `.claude/rules/reclaim-routed-work.md` rule 4, applied to
    the grants table itself.
    """
    out = {"by_scope": {}, "unkeyed": [], "qualified": {}, "error": None}
    if world_dir is None:
        out["error"] = "no WORLD_PATH"
        return out
    path = world_dir / "conventions" / "capability-routing.md"
    if not path.is_file():
        out["error"] = f"not found: {path}"
        return out
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as e:
        out["error"] = f"read failed: {e}"
        return out

    in_section = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            in_section = stripped.lower().startswith("## standing user grants")
            continue
        if not in_section:
            continue
        m = _GRANT_ROW.match(stripped)
        if not m:
            continue
        grant_id, rest = m.group(1), m.group(2)
        cells = [c.strip() for c in rest.split("|")]
        if not cells:
            continue
        head = _scope_head(cells[0])
        # : everything the head CUT OFF is the qualifier, and that is
        # where a carve-out lives ("...  Excludes credentials that require a
        # human account."). `_scope_head` is right that scanning the whole cell
        # inverts meaning, and the goal is right that the cut hides carve-outs —
        # both are true, because a token-presence test on prose cannot express
        # "granted EXCEPT when X" in either direction. So record the tail rather
        # than choosing a side, and let the verdict refuse to claim coverage
        # from a head match when a qualifier exists (see `_assess_user_leg`).
        tail = cells[0][len(head):].strip().lstrip(".").strip()
        if tail:
            out["qualified"][grant_id] = tail[:220]
        hits = [s for s in sorted(VALID_USER_LEG_SCOPES)
                if re.search(rf"(?<![\w-]){re.escape(s)}(?![\w-])", head, re.I)]
        # : ALSO honour an explicit "Retires ... the `user_leg_scope`
        # tokens `x`, `y`" declaration anywhere in the cell -- see _retired_scopes.
        hits = sorted(set(hits) | set(_retired_scopes(cells[0])))
        if hits:
            for s in hits:
                out["by_scope"].setdefault(s, []).append(grant_id)
        else:
            out["unkeyed"].append((grant_id, head[:90]))
    return out


# Categories whose guardrails can record a standing grant (): a merge-now grant, a
# no-alert-email grant, a repo-specific merge grant all land as guardrails, never in the table.
_GUARDRAIL_GRANT_CATEGORIES = ("coordination", "capability-routing")


def _parse_guardrail_grants(world_dir) -> dict:
    """{"by_scope": {scope_token: [guard-id, ...]}, "error": str|None} from guardrails.

    The table join above never read a guardrail, so a human leg retired by a standing grant
    recorded as a GUARDRAIL read keep/undeclared forever (measured 2026-08-18 on a merge
    authorization goal whose two guardrail-grants had retired its leg). This is the same join
    over the second grant store, with the same safety rule: a guardrail keys a scope ONLY
    through the explicit declaration `_retired_scopes` reads ("Retires ... the `user_leg_scope`
    tokens `x`"). Prose that merely mentions a scope word keys nothing: nearly every active
    guardrail says "commit" or "push", so a token scan over rule text would recommend removing
    the human on noise (the failure `_scope_head` exists to refuse). Active, unexpired rows in
    the two grant categories only. Fail-open: an unreadable store is reported, never raised.
    """
    out = {"by_scope": {}, "error": None}
    if world_dir is None:
        out["error"] = "no WORLD_PATH"
        return out
    path = Path(world_dir) / "guardrails.jsonl"
    if not path.is_file():
        out["error"] = f"not found: {path}"
        return out
    try:
        rows = _load_jsonl(path)
    except Exception as e:
        out["error"] = f"read failed: {e}"
        return out
    for r in rows:
        if r.get("status") != "active" or r.get("valid_to"):
            continue
        if r.get("category") not in _GUARDRAIL_GRANT_CATEGORIES:
            continue
        text = " ".join(str(r.get(k) or "") for k in ("rule", "trigger_condition", "action_hint"))
        for s in _retired_scopes(text):
            out["by_scope"].setdefault(s, []).append(r.get("id"))
    return out


def _run_gate(failure_reason: str, agent_env: str) -> dict:
    """Invoke capability-gate.py with JSON output. Returns parsed dict or {}.

    Uses --intended-participants user so the gate evaluates as if the goal
    were being routed to [user] right now — matches the original decision
    point we're auditing after the fact.
    """
    env = dict(os.environ)
    env["MIND_AGENT"] = agent_env
    try:
        r = subprocess.run(
            [sys.executable, str(GATE_PY),
             "--failure-reason", failure_reason,
             "--intended-participants", "user",
             "--caller-context", "audit",
             "--output", "json"],
            capture_output=True, text=True, env=env,
            encoding="utf-8", errors="replace",
        )
    except Exception as e:
        return {"error": f"gate invocation failed: {e}"}
    if not r.stdout.strip():
        return {"error": "gate produced no output",
                "stderr": (r.stderr or "")[:200]}
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError as e:
        return {"error": f"gate json parse failed: {e}"}


def _update_goal_participants(source: str, goal_id: str,
                              new_participants: list) -> tuple:
    """Call aspirations.py update-goal to set participants. Returns (ok, msg)."""
    env = dict(os.environ)
    # update-goal resolves the queue by --source argument
    try:
        r = subprocess.run(
            [sys.executable, str(ASP_PY),
             "--source", source,
             "update-goal", goal_id, "participants",
             json.dumps(new_participants)],
            capture_output=True, text=True, env=env,
            encoding="utf-8", errors="replace",
        )
    except Exception as e:
        return False, f"update-goal invocation failed: {e}"
    if r.returncode != 0:
        return False, f"rc={r.returncode} stderr={(r.stderr or '').strip()[:200]}"
    return True, (r.stdout or "").strip() or "ok"


def _log_reclassification(world_dir: Path, record: dict) -> None:
    """Append to world/audit-user-to-agent.jsonl. Fail-silent on write errors."""
    if world_dir is None:
        print("[audit-user-to-agent] WARN: no WORLD_PATH -> cannot log",
              file=sys.stderr)
        return
    path = world_dir / "audit-user-to-agent.jsonl"
    try:
        locked_append_jsonl(str(path), record)
    except Exception as e:
        print(f"[audit-user-to-agent] WARN: log append failed: {e}",
              file=sys.stderr)


_REFUSAL_LEDGER = "audit-user-to-agent-refusals.jsonl"


def _load_refusal_ledger(world_dir) -> dict:
    """goal_id -> the LATEST refusal record for it. Missing ledger -> {}.

    The drop lane had no memory (g-115-5499): three runs surfaced the same six
    goals byte-for-byte, 8 lifetime opportunities against 8 refusals and 0 true
    positives. The determinations existed — in the deployment's prose
    capability-routing convention, which the audit cannot parse. This is the
    machine-readable half so a refusal recorded once is a refusal the next run
    can join on.

    Last-write-wins is deliberate: a re-refusal with a corrected reason must
    supersede the original, because a refusal stored with a factually wrong
    reason is worse than none — it gets re-derived wrongly on every future run.
    """
    if world_dir is None:
        return {}
    out = {}
    for rec in _load_jsonl(world_dir / _REFUSAL_LEDGER):
        gid = rec.get("goal_id")
        if gid:
            out[gid] = rec
    return out


def _record_refusal(world_dir, record: dict) -> tuple:
    """Append one refusal to the ledger. Returns (ok, message).

    Loud on failure, unlike `_log_reclassification`: that one logs an action
    already taken, so losing the log loses a record. Losing THIS write loses
    the suppression itself, and the goal silently re-surfaces forever — the
    exact defect being fixed.
    """
    if world_dir is None:
        return False, "no WORLD_PATH -- cannot record a refusal"
    try:
        locked_append_jsonl(str(world_dir / _REFUSAL_LEDGER), record)
    except Exception as e:
        return False, f"ledger append failed: {e}"
    return True, str(world_dir / _REFUSAL_LEDGER)


def _find_goal(world_dir, goal_id: str) -> tuple:
    """(source label, goal) for `goal_id` in the world queue, then every agent
    queue, whatever its status; (None, None) when absent. Reads the same local
    queue files the audit reads, so it shares their staleness."""
    sources = []
    if world_dir is not None:
        sources.append(("world", world_dir / "aspirations.jsonl"))
    for a in _discover_agents():
        sources.append((a, _agent_dir(a) / "aspirations.jsonl"))
    for label, path in sources:
        for asp in _load_jsonl(path):
            for g in (asp.get("goals") or []):
                if g.get("id") == goal_id:
                    return label, g
    return None, None


def _record_drop(goal_id: str, world_dir, agent: str) -> int:
    """Receipt a user-leg drop that has ALREADY happened (--record-drop).

    The row is a receipt, so it may only describe an action that took place: the
    goal is read back and 'user' must be gone from its participants, else the
    receipt is refused. The covering grants come from the goal's declared
    user_leg_scope joined to the Standing User Grants table, the join the drop
    lane reports, so the row cites the grant the verdict named and not one typed
    from memory. A QUALIFIED grant is receipted with its carve-out in `note`.
    The drop lane itself still never mutates (see main).
    """
    label, goal = _find_goal(world_dir, goal_id)
    if goal is None:
        print(f"[audit-user-to-agent] --record-drop: {goal_id} is in neither the world "
              "queue nor any agent queue.", file=sys.stderr)
        return 2
    parts = [str(p).strip().lower() for p in (goal.get("participants") or [])]
    if "user" in parts:
        print(f"[audit-user-to-agent] --record-drop refused: {goal_id} still lists 'user' "
              f"in participants {parts}. Apply the drop first (a receipt describes an "
              "action that happened); if the drop is done, this queue file may lag the "
              "store, so re-run once it has synced.", file=sys.stderr)
        return 2
    scope = (goal.get("user_leg_scope") or "").strip()
    grants = _parse_standing_grants(world_dir)
    covering = grants["by_scope"].get(scope, []) if scope else []
    if not covering:
        why = grants.get("error") or (
            f"no standing grant keys to user_leg_scope={scope!r}" if scope
            else "the goal declares no user_leg_scope")
        print(f"[audit-user-to-agent] --record-drop: nothing to receipt, {why}. If a grant "
              "licensed the drop anyway, cite it with grant-use.sh record.", file=sys.stderr)
        return 2
    qualified = grants.get("qualified") or {}
    rows = []
    for gid in covering:
        try:
            rows.append(grant_use.record(
                gid, f"dropped the user leg (user_leg_scope={scope})",
                f"{goal_id}: {(goal.get('title') or '')[:80]}", goal_id=goal_id,
                writer="audit-user-to-agent-drop", agent=agent, world_dir=world_dir,
                note=(f"qualifier: {qualified[gid]}" if gid in qualified else None)))
        except Exception as e:
            print(f"[audit-user-to-agent] --record-drop: receipt for {gid} NOT written: {e}",
                  file=sys.stderr)
            return 1
    for row in rows:
        print(json.dumps(row, ensure_ascii=True))
    return 0


# Verdicts that ASK THE READER to act. Only these are suppressible: a `keep`
# needs no memory (it already says "leave it alone"), and suppressing an
# `undeclared` or a `scope-unrecognized` would hide a backfill or a vocabulary
# reconciliation that is still owed.
_ACTIONABLE_VERDICTS = ("grant-covered", "grant-qualified")
# A guardrail-grant review is report-only and is NOT actionable (--record-drop receipts TABLE
# grants), but a determination already made on it must not re-present cold either.
_SUPPRESSIBLE_VERDICTS = _ACTIONABLE_VERDICTS + ("guardrail-grant",)


def _apply_refusals(verdicts: list, refusals: dict) -> int:
    """Rewrite already-refused actionable verdicts in place. Returns the count.

    A post-pass rather than a parameter on `_assess_user_leg`, so that function
    keeps answering exactly one question — "is the user still needed?" — and its
    existing tests keep pinning it unchanged.
    """
    n = 0
    for v in verdicts:
        if v.get("verdict") not in _SUPPRESSIBLE_VERDICTS:
            continue
        prior = refusals.get(v.get("goal_id"))
        if not prior:
            continue
        v["prior_verdict"] = v["verdict"]
        v["verdict"] = "previously-refused"
        v["prior"] = {k: prior.get(k) for k in ("run_date", "verdict", "reason")}
        v["reason"] = (
            f"already determined on {prior.get('run_date') or '(no date)'}: "
            f"{prior.get('verdict') or 'refused'} -- {prior.get('reason') or '(no reason recorded)'}"
        )
        n += 1
    return n


def _apply_promote_refusals(candidates: list, refusals: dict) -> list:
    """Split already-refused promote candidates out of the lane. Returns (kept,
    suppressed) with each suppressed candidate's verdict rewritten in place.

    The promote lane had no memory (g-115-13454): a candidate correctly refused
    with --record-refusal still re-presented on every run, byte-for-byte, the
    same cold-re-presentation defect g-115-5499 fixed for the drop lane. The
    gate runs fresh each time, so a previously-refused [user]-only goal that
    still trips a capability keyword re-surfaces as a promote opportunity and
    reads to the reader as a fresh one.

    Lane-scoped by verdict: a promotion refusal records verdict "promote"
    (see the --record-refusal default below), never a drop-lane verdict, so a
    drop-lane "keep" row on the same goal_id cannot suppress its promotion and
    vice versa. Deliberate provenance is never written -- the candidate stays
    in the queue, it is only not re-presented.
    """
    kept, suppressed = [], []
    for c in candidates:
        prior = refusals.get(c["goal"]["id"])
        if not prior or prior.get("verdict") != "promote":
            kept.append(c)
            continue
        c["verdict"] = "previously-refused"
        c["prior"] = {k: prior.get(k)
                      for k in ("run_date", "verdict", "reason")}
        c["reason"] = (
            f"already determined on {prior.get('run_date') or '(no date)'}: "
            f"{prior.get('reason') or '(no reason recorded)'}"
        )
        suppressed.append(c)
    return kept, suppressed


def _assess_user_leg(cand: dict, grants: dict) -> dict:
    """Lane P drop-check for an ['agent', 'user'] goal.

    The user-only lane asks "should the AGENT be involved?" and answers it
    with the capability gate. This lane asks the opposite and harder
    question -- "is the USER still needed?" -- which the gate cannot answer:
    the gate scores agent capability, and the agent already being capable
    says nothing about whether the human leg is discharged.

    The answer is decidable exactly when the user's leg was DECLARED. That
    is what `user_leg_scope` is for, and the creation-time advisory already
    says so in as many words: "Standing-grant matching will fall back to
    prose recognition." Matching a declared scope token against the granted
    scopes is that matching, done for real -- an exact join between two
    vocabularies that already existed and had never been connected.

    Verdicts:
      grant-covered -> a standing grant covers this scope; the user's leg is
                       already approved, so `user` can come off. RECOMMEND.
      keep          -> scope declared and NOT granted. Correct as routed.
      undeclared    -> no `user_leg_scope`; the leg was never written down,
                       so nothing can re-derive it mechanically. The fix is
                       to backfill the field, not to guess.
      scope-unrecognized
                    -> a `user_leg_scope` IS written down but is not one canonical
                       token (a word outside VALID_USER_LEG_SCOPES, or a canonical
                       head followed by prose or a second token), so it cannot join
                       the grants table. The opposite remedy to `undeclared`: the
                       leg is already declared, so reconcile the vocabulary rather
                       than backfill. Neither verdict ever reads as granted.
      deliberate    -> the user directed this routing. Never touch.
      question      -> an owner question filed as a goal. Its user leg IS the owner's
                       answer, so there is nothing here to drop; reclaiming it is lane Q.
                       Decided BEFORE the scope join: a grant that covers the scope does
                       not answer the question.

    Returns a verdict dict; NEVER mutates. Dropping the human is a one-way
    door inside the loop, and the field it depends on is populated on a
    small minority of goals -- so this half of the audit reports and the
    re-derivation stays with the reader.
    """
    g = cand["goal"]
    scope = (g.get("user_leg_scope") or "").strip()
    base = {
        "goal_id": g.get("id"),
        "aspiration_id": cand["aspiration_id"],
        "source": cand["source"],
        "title": g.get("title", ""),
        "status": g.get("status"),
        "user_leg_scope": scope or None,
        "participants": g.get("participants"),
    }
    if cand.get("deliberate"):
        return {**base, "verdict": "deliberate",
                "reason": f"origin_signal={g.get('origin_signal')!r} -- user directed "
                          "this routing; the reversal is the user editing participants"}
    if cand.get("question"):
        return {**base, "verdict": "question",
                "reason": f"origin_signal={g.get('origin_signal')!r} -- an owner question filed "
                          "as a goal. The user leg IS the owner's answer, so lane P has "
                          "nothing to drop; reclaiming it is lane Q "
                          "(.claude/rules/reclaim-routed-work.md)"}
    if not scope:
        return {**base, "verdict": "undeclared",
                "reason": "no user_leg_scope -- the user's leg was never declared, so "
                          "no standing grant can match it and no sweep can re-derive "
                          "it. Backfill with: aspirations-update-goal.sh "
                          f"{g.get('id')} user_leg_scope <scope>",
                "valid_scopes": sorted(VALID_USER_LEG_SCOPES)}
    if scope not in VALID_USER_LEG_SCOPES:
        return {**base, "verdict": "scope-unrecognized",
                "reason": f"user_leg_scope={scope!r} is written down but is not exactly one "
                          "canonical token, so it cannot join the grants table. The leg is "
                          "already declared, so a backfill is the wrong remedy: write the "
                          "bare canonical token and move the prose to progress_note, or "
                          "extend VALID_USER_LEG_SCOPES when no token names this leg",
                "valid_scopes": sorted(VALID_USER_LEG_SCOPES)}
    covering = grants.get("by_scope", {}).get(scope, [])
    if covering:
        qualified = grants.get("qualified", {})
        unqualified = [gid for gid in covering if gid not in qualified]
        # : a grant whose scope cell continues past its declarative
        # head is QUALIFIED, and the qualifier is where the carve-out lives —
        # which is precisely the residual human leg. A label match against the
        # head cannot see it, so it must not claim coverage. Downgrading to a
        # REVIEW verdict is the one move that is safe in both directions: it
        # neither recommends removing a human on evidence that cannot express
        # an exception, nor silently drops the grant from the report.
        # An UNqualified covering grant is unaffected and still recommends.
        if not unqualified:
            return {**base, "verdict": "grant-qualified", "grants": covering,
                    "grant_qualifiers": {gid: qualified[gid] for gid in covering},
                    "reason": f"user_leg_scope={scope!r} matches "
                              f"{', '.join(covering)} (by scope head or by an explicit "
                              f"'Retires ... user_leg_scope tokens' declaration), but "
                              "every one of those grants is "
                              "QUALIFIED past its head, and a scope-label match cannot "
                              "evaluate a carve-out. Read the qualifier and decide; this "
                              "is NOT a recommendation to drop 'user'."}
        return {**base, "verdict": "grant-covered", "grants": unqualified,
                "reason": f"user_leg_scope={scope!r} is covered by "
                          f"{', '.join(unqualified)} -- the user has standing-approved this "
                          "scope, so the user leg is already discharged. Drop 'user' from "
                          "participants; if the agent leg is also done, close the goal."}
    gr_covering = grants.get("guardrail_by_scope", {}).get(scope, [])
    if gr_covering:
        # : no TABLE grant covers this scope, but a GUARDRAIL declares it retired.
        # Always a REVIEW, never a drop recommendation: a guardrail carries conditions in prose
        # that a token join cannot evaluate, and removing the human is a one-way door.
        return {**base, "verdict": "guardrail-grant", "guardrails": gr_covering,
                "reason": f"user_leg_scope={scope!r} matches no standing-grants TABLE row, but "
                          f"{', '.join(gr_covering)} declare(s) that scope retired (an explicit "
                          "'Retires ... user_leg_scope tokens' clause). Read the guardrail(s) "
                          "and decide; this is NOT a recommendation to drop 'user'. If it is a genuine "
                          "standing grant, record it in the standing-grants table, which is "
                          "the store the readers read (rb-5965)."}
    return {**base, "verdict": "keep",
            "reason": f"user_leg_scope={scope!r} matches no standing grant -- the user "
                      "leg is real and this routing is correct"}


def _summarize(cands: list) -> str:
    """Short goal summary: title truncated + aspiration + source."""
    lines = []
    for c in cands:
        g = c["goal"]
        title = (g.get("title") or "")[:70]
        lines.append(f"  [{c['source']}/{c['aspiration_id']}] {g['id']}: {title}")
    return "\n".join(lines) if lines else "  (none)"


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Reclaim lane P: promote [user] goals to [agent, user], and "
                    "re-derive whether 'user' is still needed on [agent, user] goals.")
    ap.add_argument("--apply", action="store_true",
                    help="Mutate goals in the PROMOTE lane. The drop lane never "
                         "mutates. Default is dry-run.")
    ap.add_argument("--limit", type=int, default=0,
                    help="Process only the first N PROMOTE candidates (for testing). "
                         "Does not bound the drop lane.")
    ap.add_argument("--agent-for-gate", default=None,
                    help="MIND_AGENT env for gate invocations. "
                         "Defaults to current session's agent or the first "
                         "discovered agent dir.")
    ap.add_argument("--output", choices=("text", "json"), default="text",
                    help="text (default) or json for programmatic consumers.")
    ap.add_argument("--record-refusal", metavar="GOAL_ID", default=None,
                    help="Record that this goal's candidacy was considered and "
                         "REFUSED (lane given by --refusal-verdict, default 'promote'), "
                         "so future runs suppress it instead of re-presenting it cold. "
                         "Requires --refusal-reason. Writes "
                         f"world/{_REFUSAL_LEDGER} and exits without running the audit.")
    ap.add_argument("--refusal-reason", metavar="TEXT", default=None,
                    help="WHY the user leg is still real. REQUIRED with "
                         "--record-refusal and deliberately not optional: a refusal "
                         "stored without a reason gets re-derived from scratch, which "
                         "is the defect the ledger exists to fix, and one stored with a "
                         "WRONG reason is worse than none.")
    ap.add_argument("--refusal-verdict", default="promote",
                    help="Determination recorded (default: 'promote' — the "
                         "promote-lane refusal the next run suppresses on. "
                         "Pass a drop-lane verdict such as 'keep' only when "
                         "recording a user-leg keep).")
    ap.add_argument("--record-drop", metavar="GOAL_ID", default=None,
                    help="Receipt a user-leg drop ALREADY APPLIED under a standing grant: "
                         "writes one grant-use row per covering grant (grant_use.py) and "
                         "exits without running the audit. Refused while 'user' is still "
                         "in the goal's participants, so a row only describes a drop that "
                         "happened. The drop lane itself still never mutates.")
    args = ap.parse_args(argv)

    _discovered = _discover_agents()
    agent_for_gate = (args.agent_for_gate
                      or os.environ.get("MIND_AGENT", "").strip()
                      or (_discovered[0] if _discovered else ""))
    if not agent_for_gate:
        print("[audit-user-to-agent] No agent found — set MIND_AGENT or create "
              "an agent dir with local-paths.conf.", file=sys.stderr)
        return 2

    # Resolve world dir from the gate-agent's local-paths.conf.
    # ASSUMPTION: all agents in this repo share the same WORLD_PATH. The audit
    # ledger lives in that shared world dir. If agents ever use separate worlds,
    # this script must grow per-agent world resolution — today it does not.
    world_dir = _world_dir_for(agent_for_gate)

    # --record-refusal is a WRITE mode and exits before the audit runs: mixing a
    # write into a reporting run would make the report describe a state that the
    # same invocation had already changed.
    if args.record_refusal:
        if not (args.refusal_reason or "").strip():
            print("[audit-user-to-agent] --record-refusal requires --refusal-reason "
                  "(a refusal with no reason is re-derived from scratch every run, "
                  "which is the defect this ledger fixes).", file=sys.stderr)
            return 2
        rec = {
            "goal_id": args.record_refusal,
            "run_date": dt.datetime.now().isoformat(timespec="seconds"),
            "verdict": args.refusal_verdict,
            "reason": args.refusal_reason.strip(),
            "recorded_by": agent_for_gate,
        }
        ok, msg = _record_refusal(world_dir, rec)
        if not ok:
            print(f"[audit-user-to-agent] refusal NOT recorded: {msg}", file=sys.stderr)
            return 1
        print(f"[audit-user-to-agent] refusal recorded for {args.record_refusal} -> {msg}")
        return 0

    # --record-drop is a WRITE mode for the same reason: it receipts a drop that
    # was applied elsewhere and exits before the audit runs.
    if args.record_drop:
        return _record_drop(args.record_drop, world_dir, agent_for_gate)

    # Build the candidate list from world/aspirations.jsonl + every agent's file.
    all_user_goals = []
    if world_dir is not None:
        all_user_goals += _find_user_participant_goals(
            "world", world_dir / "aspirations.jsonl")
    for a in _discover_agents():
        all_user_goals += _find_user_participant_goals(
            a, _agent_dir(a) / "aspirations.jsonl")

    # Lane split. user-only runs the promote path below (unchanged); agent-user
    # runs the report-only drop check. Deliberate user routings are excluded
    # from promotion but still assessed and counted, so they appear in the
    # report as "left alone, and here is why" rather than vanishing.
    grants = _parse_standing_grants(world_dir)
    gr_grants = _parse_guardrail_grants(world_dir)
    grants["guardrail_by_scope"] = gr_grants["by_scope"]
    grants["guardrail_error"] = gr_grants["error"]
    leg_verdicts = [_assess_user_leg(c, grants)
                    for c in all_user_goals if c["shape"] == "agent-user"]
    refusals = _load_refusal_ledger(world_dir)
    suppressed = _apply_refusals(leg_verdicts, refusals)
    candidates = [c for c in all_user_goals
                  if c["shape"] == "user-only" and not c["deliberate"]]
    # : the promote lane now honours the refusal ledger too. Before
    # this, only the drop lane was joined against it, so a [user]-only goal
    # correctly refused on a prior run re-presented cold on every later run.
    candidates, promote_suppressed = _apply_promote_refusals(candidates, refusals)
    deliberate_user_only = [c for c in all_user_goals
                            if c["shape"] == "user-only" and c["deliberate"]]

    if args.limit and args.limit > 0:
        candidates = candidates[:args.limit]

    # Header goes to STDERR under --output json so stdout stays a single parseable
    # document. A human-readable banner ahead of the JSON makes `| json.load`
    # fail on char 1, which is exactly how a machine-readable mode ends up
    # documented but unusable.
    print(f"[audit-user-to-agent] {len(all_user_goals)} non-terminal goal(s) carry "
          f"'user': {len(candidates)} promotable user-only, "
          f"{len(deliberate_user_only)} deliberate user-only, "
          f"{len(leg_verdicts)} [agent, user]",
          file=(sys.stderr if args.output == "json" else sys.stdout))

    # NO early return on an empty promote lane. That return used to end the run
    # here, and on the live queue `candidates` is legitimately 0 -- so an early
    # exit would print a clean line and silently skip the entire drop lane,
    # reproducing the invisibility this change exists to fix.

    reclassified = []
    unchanged = []
    errors = []

    for c in candidates:
        g = c["goal"]
        failure_reason = (g.get("title") or "").strip()
        desc = (g.get("description") or "").strip()
        if desc:
            failure_reason += "\n" + desc[:500]
        if not failure_reason:
            errors.append({"goal_id": g["id"], "reason": "no title/description"})
            continue

        gate = _run_gate(failure_reason, agent_for_gate)
        if gate.get("error"):
            errors.append({"goal_id": g["id"], "reason": gate["error"]})
            continue

        matches = gate.get("matches") or []
        narrative_patterns = gate.get("narrative_patterns") or []

        # : include narrative-pattern matches as a reclassification
        # signal. Today the gate's would_block only flips on capability-keyword
        # matches; narrative-only matches are pure telemetry at CREATE_BLOCKER
        # time (insufficient signal alone for a hard refusal). At AUDIT time,
        # however, a [user]-only goal whose title/description carries narrative
        # phrasings like "user approves X" or "pending user sign-off" is a
        # routing-drift candidate even without a capability-keyword hit — the
        # narrative phrasing IS the drift signature. Flag for reclassification
        # so a follow-up can verify whether the user-routing was intentional.
        if not matches and not narrative_patterns:
            unchanged.append(c)
            continue

        # Match found (capability OR narrative) — propose promotion to [agent, user].
        if matches:
            top = matches[0]
            matched = top.get("skill") or (top.get("row") or "")[:80] or "(unknown)"
            matched_kw = top.get("matched_keyword") or ""
        else:
            matched = f"narrative-only: {narrative_patterns[0]}"
            matched_kw = narrative_patterns[0]

        action = {
            "goal_id": g["id"],
            "aspiration_id": c["aspiration_id"],
            "source": c["source"],
            "title": g.get("title", ""),
            "old_participants": ["user"],
            "new_participants": ["agent", "user"],
            "matched_capability": matched,
            "matched_keyword": matched_kw,
            "match_count": len(matches),
            "narrative_patterns": narrative_patterns,
        }

        if args.apply:
            # Determine source for aspirations.py: 'world' or 'agent'. For agent
            # sources, MIND_AGENT must point at the owning agent so the script
            # reads the right <agent>/aspirations.jsonl.
            if c["source"] == "world":
                update_source = "world"
                env_agent = agent_for_gate
            else:
                update_source = "agent"
                env_agent = c["source"]
            os.environ["MIND_AGENT"] = env_agent
            ok, msg = _update_goal_participants(
                update_source, g["id"], ["agent", "user"])
            os.environ["MIND_AGENT"] = agent_for_gate  # restore
            action["applied"] = bool(ok)
            if not ok:
                action["apply_error"] = msg[:200]
                errors.append({"goal_id": g["id"], "reason": f"update failed: {msg[:200]}"})
                continue
            _log_reclassification(world_dir, {
                "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
                **action,
            })

        reclassified.append(action)

    by_verdict = {}
    for v in leg_verdicts:
        by_verdict.setdefault(v["verdict"], []).append(v)

    if args.output == "json":
        json.dump({
            "promote_lane": {
                "candidates": len(candidates),
                "reclassified": reclassified,
                "unchanged": [c["goal"]["id"] for c in unchanged],
                "deliberate_skipped": [c["goal"]["id"] for c in deliberate_user_only],
                "suppressed_previously_refused": [
                    {"goal_id": c["goal"]["id"], "reason": c["reason"],
                     "prior": c["prior"]}
                    for c in promote_suppressed],
                "errors": errors,
            },
            "drop_lane": {
                "assessed": len(leg_verdicts),
                "counts": {k: len(v) for k, v in sorted(by_verdict.items())},
                "suppressed_previously_refused": suppressed,
                "actionable": sum(len(by_verdict.get(v, [])) for v in _ACTIONABLE_VERDICTS),
                "refusal_ledger_size": len(refusals),
                "verdicts": leg_verdicts,
            },
            "grants": {
                "by_scope": grants.get("by_scope", {}),
                "unkeyed": [{"grant": gid, "head": head}
                            for gid, head in grants.get("unkeyed", [])],
                "error": grants.get("error"),
                "guardrail_by_scope": grants.get("guardrail_by_scope", {}),
                "guardrail_error": grants.get("guardrail_error"),
            },
            "applied": bool(args.apply),
        }, sys.stdout, indent=1)
        print("")
        return 0

    # --- Report: lane 1, promote [user] -> [agent, user] ---
    print("")
    print(f"Would reclassify: {len(reclassified)}")
    for a in reclassified:
        flag = " [APPLIED]" if a.get("applied") else " [DRY-RUN]"
        print(f"  {a['goal_id']}: '{a['title'][:50]}'{flag}")
        print(f"    [{a['source']}/{a['aspiration_id']}] match: "
              f"{a['matched_capability']} (kw: {a['matched_keyword']})")
    print(f"\nUnchanged (no match): {len(unchanged)}")
    if unchanged:
        print(_summarize(unchanged))
    if promote_suppressed:
        print(f"\nPreviously refused (promote lane), not re-asked: {len(promote_suppressed)}")
        for c in promote_suppressed:
            print(f"  {c['goal']['id']:<16} {c['reason']}")
    if deliberate_user_only:
        print(f"\nDeliberate user routing, left alone: {len(deliberate_user_only)}")
        print(_summarize(deliberate_user_only))
    if errors:
        print(f"\nErrors: {len(errors)}")
        for e in errors:
            print(f"  {e['goal_id']}: {e['reason']}")

    # --- Report: lane 2, is the user still needed on [agent, user]? ---
    print("")
    print("=" * 68)
    print(f"[agent, user] user-leg re-derivation: {len(leg_verdicts)} goal(s)")
    if grants.get("error"):
        print(f"  standing grants UNREADABLE ({grants['error']}) -- every scope "
              "below is reported as ungranted, which is the fail-safe direction "
              "but is NOT evidence the user leg is real")
    else:
        print(f"  granted scopes: "
              f"{ {k: v for k, v in sorted(grants['by_scope'].items())} or '(none)'}")
    print("=" * 68)

    # Outcome 4 (): say "everything here was already decided" instead
    # of re-listing it. A run that re-presents six known refusals cold reads as
    # six fresh opportunities, and invites a hurried reader to reverse six
    # determinations they cannot see were already made.
    actionable_now = sum(len(by_verdict.get(v, [])) for v in _ACTIONABLE_VERDICTS)
    if suppressed and not actionable_now:
        print(f"\nNo new drop-lane candidates: all {suppressed} were previously "
              "refused and are recorded in the ledger.")
    elif suppressed:
        print(f"\nSuppressed {suppressed} previously-refused candidate(s); "
              f"{actionable_now} remain(s) undetermined.")

    for verdict, label in (
        ("grant-covered", "DROP 'user' -- a standing grant already covers this leg"),
        ("grant-qualified", "REVIEW -- grant head matches but is QUALIFIED; read the "
                            "carve-out. NOT a recommendation to drop"),
        ("undeclared", "UNDECLARED user leg -- cannot be re-derived until backfilled"),
        ("scope-unrecognized", "SCOPE UNRECOGNIZED -- a user_leg_scope is written down but is not "
                               "one canonical token; reconcile the vocabulary, do NOT backfill"),
        ("guardrail-grant", "REVIEW -- no table grant, but a GUARDRAIL declares this scope "
                            "retired; read it. NOT a recommendation to drop"),
        ("keep", "keep -- user leg is real and ungranted"),
        ("deliberate", "deliberate -- user directed this routing"),
        ("question", "question -- an owner question filed as a goal; the user leg IS "
                     "the answer (lane Q, not lane P)"),
        ("previously-refused", "previously refused -- already determined, not re-asked"),
    ):
        rows = by_verdict.get(verdict, [])
        if not rows:
            continue
        print(f"\n{label}: {len(rows)}")
        for v in rows:
            print(f"  {v['goal_id']:<16} {v['status']:<9} "
                  f"scope={v['user_leg_scope'] or '-'}  {v['title'][:58]}")
            if verdict in ("grant-covered", "grant-qualified", "guardrail-grant",
                           "undeclared", "scope-unrecognized", "previously-refused"):
                print(f"      -> {v['reason']}")
            for gid, qual in (v.get("grant_qualifiers") or {}).items():
                print(f"      qualifier on {gid}: {qual}")

    if actionable_now:
        print("\nTo stop a candidate re-surfacing cold on every run, record the "
              "determination:")
        print("  py -3 core/scripts/audit-user-to-agent.py --record-refusal <goal-id> \\\n"
              "      --refusal-verdict keep --refusal-reason \"<why the user leg is still real>\"")
        print("\nOnce the user leg of a grant-covered goal has been dropped, receipt the grant use:")
        print("  py -3 core/scripts/audit-user-to-agent.py --record-drop <goal-id>")

    if grants.get("unkeyed"):
        print(f"\nGrants no goal can key to: {len(grants['unkeyed'])}")
        print("  These rows grant real permission, but their scope head uses none of")
        print("  the user_leg_scope vocabulary, so no goal can ever match them here.")
        print(f"  Vocabulary: {sorted(VALID_USER_LEG_SCOPES)}")
        for gid, head in grants["unkeyed"]:
            print(f"    {gid}: {head}")

    print("\nThe drop lane NEVER mutates: --apply governs the promote lane only.")
    print("Removing the human is a one-way door inside the loop, and user_leg_scope")
    print("is populated on a minority of goals -- so this half reports and you decide.")
    if not args.apply:
        print("\n(dry-run -- pass --apply to mutate goals in the promote lane)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
