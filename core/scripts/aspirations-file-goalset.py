#!/usr/bin/env python3
"""aspirations-file-goalset — file a planned, dependency-wired goal set into ONE
aspiration, and survive being interrupted (gap-021 / g-115-11018).

    aspirations-file-goalset.sh <plan.json | -> [--source world|agent] [--dry-run]

WHY THIS EXISTS
``blocked_by`` takes goal IDs and the daemon assigns IDs at add time, so a plan
whose goals block one another can only be filed one goal at a time, in
dependency order, feeding each assigned ID into its dependents. That loop was
hand-rolled three times (for 15, 31 and 13 goals), and the copies ran into these
hazards by hand:
  - the duplication gate refuses goals that merely share the plan's vocabulary;
  - the gate pipeline is slow enough to outlast a tool timeout, which leaves the
    caller not knowing whether the goal landed;
  - re-running after that files the goals that DID land a second time.

THE PLAN (JSON; "-" reads stdin)
    {"plan_id":    "widget-rollout",             # unique label for THIS plan
     "aspiration": "asp-NNN",                    # must already exist (goals: [] is fine)
     "defaults":   {"origin_signal": "...", "participants": ["agent"]},
     "goals": [
       {"ref": "schema",  "title": "...", "description": "..."},
       {"ref": "rollout", "title": "...", "description": "...",
        "blocked_by": ["schema", "g-123-45"],    # a ref of this plan, or an existing goal id
        "override_duplication": "why the gate's match is a false positive"}]}

Every other key is a goal field and reaches the daemon unchanged, so the
daemon's own gates still judge each goal (its origin-signal gate requires an
origin_signal: put it in ``defaults``). ``defaults`` sits under each goal and a
goal's own value replaces it wholesale. ``ref`` and ``override_duplication`` are
plan-only and are never sent.

RESUME KEY
Each goal is filed carrying the tag ``plan-ref:<plan_id>/<ref>``. Before every
add, and again after any add that errored, the script asks the store for a goal
with that tag (exact list membership). A goal found is never filed twice, so
re-running a finished or half-finished plan is safe; an add that errored but
landed is adopted (status ``landed``). The tag is used rather than
``origin_signal`` because plans legitimately share one origin_signal across every
goal, and the origin-signal gate can rewrite a signal it does not accept. An
ambiguous tag (two goals carry it) is reported, never guessed at.

AN UNANSWERED ADD IS NOT A DROPPED ADD (guard-7374)
An add that was sent and never answered (a timeout, or this process killed by a
tool timeout) can still land minutes later: under lock contention one whose
read-back was still empty ~14 min after the send landed anyway, and the gate scan
before the write takes no write hold, so an empty read-back does not rule it out.
Re-running at once double-filed twice, and a third retry was stopped only by the
duplication gate. No delay is a proven bound; 20 minutes is a margin over the
longest one measured. So every add is recorded in a write-ahead hold file BEFORE
it is sent, and any answer from the daemon (success or refusal) erases the record;
only silence leaves one. A re-run finds the goal by tag if it landed. If it did
not, the script refuses to refile that goal (status ``held``, exit 5) until 20
minutes have passed since it was sent. Do not re-run in the same turn: come back
at a later iteration boundary.
The record is a machine-local file in the OS temp dir (ayoai-goalset-holds-<agent>/
<plan_id>.json, printed in the ``held`` detail), so it does not follow the plan to
another box; deleting it lifts the hold.

DUPLICATION GATE
Never overridden automatically. A goal the gate refuses is reported as
``refused`` (error ``goal_duplication_blocked``) with the gate's ``failing_checks``
and the goals it ``matches``, and its dependents as ``skipped-blocker``;
independent goals still file, so one run lists every refusal. READ each matched
goal. If the work is genuinely distinct, reword the goal or add
``override_duplication`` (a one-line ASCII justification that NAMES the matched
goal ids: the gate clears only the matches an override names), then re-run.

STATUSES (per goal)
  filed          added now
  present        already in the store from an earlier run
  landed         the add errored, the goal is in the store anyway
  would-file     --dry-run: not in the store yet
  refused        the daemon answered 4xx (gate verdict, validation, ambiguity)
  skipped-blocker  a prerequisite has no goal id
  failed         transport/server error and the goal is not in the store
  held           an earlier add for it was sent and never answered: not refiled yet
  not-attempted  the run halted before reaching it

EXIT CODES
  0  every goal has an id (or, with --dry-run, the plan is valid and lookups work)
  1  plan unreadable or invalid — nothing was written
  2  bad command line (argparse)
  3  refused by the Mind-store write guard (wrapper)
  4  some goals refused or skipped behind a refusal — fix the plan, re-run
  5  the run stopped on a transport/server failure or a held goal — re-run LATER

The per-request daemon timeout defaults to 300 s here (``RT_CURL_TIMEOUT``
overrides); the gate pipeline scans the whole goal corpus before the write.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import _rt  # noqa: E402  canonical Python -> daemon client (post-cutover; see _rt.py)

REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
ASP_RE = re.compile(r"^asp-\d+$")
GOAL_ID_RE = re.compile(r"^g-\d+-\d+(?:-[a-z])?$")

PLAN_ONLY_KEYS = ("ref", "override_duplication")
# An answer that repeats for every remaining goal, so the run stops at the first.
FATAL_REFUSALS = frozenset(
    {"aspiration_not_found", "invalid_asp_id", "invalid_source", "missing_param"})

EXIT_OK, EXIT_INVALID, EXIT_REFUSED, EXIT_INTERRUPTED = 0, 1, 4, 5

# How long after an UNANSWERED add the goal may not be refiled. guard-7374 measured a
# create still invisible ~14 min after the send that landed anyway; 20 min is a margin.
HOLD_SECONDS = 1200


def tag_for(plan_id, ref):
    return "plan-ref:%s/%s" % (plan_id, ref)


def hold_path(plan_id):
    """The plan's write-ahead hold file: machine-local, never synced, never drained,
    in the same off-tree shape as the suite runner's log dir."""
    agent = os.environ.get("MIND_AGENT") or "shared"
    return Path(tempfile.gettempdir()) / ("ayoai-goalset-holds-" + agent) / (plan_id + ".json")


class Holds:
    """Write-ahead record of adds that were SENT and not yet answered (see the module
    docstring). ``start`` before sending, ``clear`` on any answer; only silence, or a
    process killed mid-request, leaves a record behind. ``path=None`` is inert."""

    def __init__(self, path=None, now=time.time):
        self.path, self.now = path, now

    def _read(self):
        try:
            data = json.loads(Path(self.path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data):
        p = Path(self.path)
        p.parent.mkdir(parents=True, exist_ok=True)
        part = p.with_name(p.name + ".part")
        part.write_text(json.dumps(data), encoding="utf-8")
        os.replace(part, p)

    def remaining(self, ref):
        """Seconds the hold on ``ref`` still has to run (0 = none, or lapsed)."""
        if self.path is None:
            return 0
        sent = self._read().get(ref)
        if not isinstance(sent, (int, float)):
            return 0
        return min(HOLD_SECONDS, max(0, HOLD_SECONDS - (self.now() - sent)))  # a clock step cannot lengthen it

    def start(self, ref):
        """Record the add BEFORE it is sent (guard-7374); an unwritable record raises, so nothing is sent."""
        if self.path is not None:
            self._write({**self._read(), ref: self.now()})

    def clear(self, ref):
        """Best effort: a record that cannot be erased only holds longer."""
        if self.path is None:
            return
        try:
            data = self._read()
            if data.pop(ref, None) is None:
                return
            if data:
                self._write(data)
            else:
                Path(self.path).unlink()  # the file exists only while some add is unanswered
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Plan validation and ordering (pure)
# ---------------------------------------------------------------------------

def _is_text(v):
    return isinstance(v, str) and bool(v.strip())


def validate_plan(plan):
    """Every problem with ``plan``, as a list of strings (empty = usable)."""
    if not isinstance(plan, dict):
        return ["plan must be a JSON object"]
    errs = []
    if not (isinstance(plan.get("plan_id"), str) and REF_RE.match(plan["plan_id"])):
        errs.append("plan_id must match %s" % REF_RE.pattern)
    if not (isinstance(plan.get("aspiration"), str) and ASP_RE.match(plan["aspiration"])):
        errs.append("aspiration must look like asp-NNN")
    defaults = plan.get("defaults", {})
    if not isinstance(defaults, dict):
        errs.append("defaults must be an object")
        defaults = {}
    for key in sorted(set(defaults) & {"id", "ref", "blocked_by", "override_duplication"}):
        errs.append("defaults must not set %r (it is per goal)" % key)
    goals = plan.get("goals")
    if not (isinstance(goals, list) and goals):
        return errs + ["goals must be a non-empty list"]

    refs = []
    for i, g in enumerate(goals):
        where = "goals[%d]" % i
        if not isinstance(g, dict):
            errs.append("%s must be an object" % where)
            continue
        ref = g.get("ref")
        if not (isinstance(ref, str) and REF_RE.match(ref)):
            errs.append("%s.ref must match %s" % (where, REF_RE.pattern))
        elif GOAL_ID_RE.match(ref):
            errs.append("%s.ref %r looks like a goal id; blocked_by could not tell them apart"
                        % (where, ref))
        elif ref in refs:
            errs.append("%s.ref %r is used twice" % (where, ref))
        else:
            refs.append(ref)
    if errs:
        return errs

    for i, g in enumerate(goals):
        where = "goals[%d] (%s)" % (i, g["ref"])
        m = {**defaults, **g}
        if "id" in m:
            errs.append("%s: id is assigned by the daemon, do not set it" % where)
        for field in ("title", "description"):
            if not _is_text(m.get(field)):
                errs.append("%s: %s must be a non-empty string" % (where, field))
        if "tags" in m and not (isinstance(m["tags"], list)
                                and all(isinstance(t, str) for t in m["tags"])):
            errs.append("%s: tags must be a list of strings" % where)
        deps = m.get("blocked_by", [])
        if not (isinstance(deps, list) and all(isinstance(d, str) for d in deps)):
            errs.append("%s: blocked_by must be a list of strings" % where)
        else:
            for d in deps:
                if d not in refs and not GOAL_ID_RE.match(d):
                    errs.append("%s: blocked_by %r is neither a ref of this plan nor a goal id"
                                % (where, d))
        why = g.get("override_duplication")
        if why is not None and not (_is_text(why) and why.isascii()
                                    and "\n" not in why and "\r" not in why):
            errs.append("%s: override_duplication must be a one-line ASCII justification "
                        "(it travels as an HTTP header)" % where)
    if errs:
        return errs
    try:
        topo_order(plan)
    except ValueError as e:
        errs.append(str(e))
    return errs


def merged_goals(plan):
    """{ref: goal with ``defaults`` underneath}, in plan order."""
    defaults = plan.get("defaults") or {}
    return {g["ref"]: {**defaults, **g} for g in plan["goals"]}


def topo_order(plan):
    """Refs with prerequisites first; plan order breaks ties. ValueError on a cycle."""
    goals = merged_goals(plan)
    deps = {r: [d for d in g.get("blocked_by") or [] if d in goals] for r, g in goals.items()}
    done, order, pending = set(), [], list(goals)
    while pending:
        ready = next((r for r in pending if all(d in done for d in deps[r])), None)
        if ready is None:
            raise ValueError("dependency cycle among: " + ", ".join(pending))
        order.append(ready)
        done.add(ready)
        pending.remove(ready)
    return order


def build_body(goal, plan_id, id_by_ref):
    """The record to POST: plan-only keys dropped, plan refs swapped for the ids
    assigned so far, the resume tag appended once after the author's own tags."""
    body = {k: v for k, v in goal.items() if k not in PLAN_ONLY_KEYS}
    if "blocked_by" in body:
        body["blocked_by"] = [id_by_ref.get(d, d) for d in body["blocked_by"]]
    tag = tag_for(plan_id, goal["ref"])
    tags = list(body.get("tags") or [])
    if tag not in tags:
        tags.append(tag)
    body["tags"] = tags
    return body


# ---------------------------------------------------------------------------
# The run (daemon access injected, so tests need no daemon)
# ---------------------------------------------------------------------------

def _gate_findings(gate_output):
    """What a gate refusal says was wrong: ``failing_checks`` (names) and
    ``matches`` (the goals it collided with), each key present only when non-empty.
    The matches are the goals to READ before rewording or overriding."""
    failing = [c for c in gate_output.get("checks") or []
               if isinstance(c, dict) and not c.get("passed", True)]
    matches = [{k: m.get(k) for k in ("goal_id", "asp_id", "title", "match_strategy")}
               for c in failing for m in c.get("matches") or [] if isinstance(m, dict)]
    out = {}
    if failing:
        out["failing_checks"] = [str(c.get("name")) for c in failing]
    if matches:
        out["matches"] = matches
    return out


def _error_info(exc):
    """(kind, daemon error name, detail, gate findings). kind 'refused' = the daemon
    answered with a 4xx verdict, which resending the same body cannot change;
    anything else is 'failed' and means the add may or may not have landed."""
    body = (getattr(exc, "body", None) or "").strip()
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    parsed = parsed if isinstance(parsed, dict) else {}
    gate = parsed.get("gate_output") if isinstance(parsed.get("gate_output"), dict) else {}
    status = getattr(exc, "status", None)
    kind = "refused" if status is not None and 400 <= status < 500 else "failed"
    why = (gate.get("reason") or parsed.get("detail") or parsed.get("message")
           or body or str(exc) or repr(exc))
    return kind, str(parsed.get("error") or ""), str(why)[:400], _gate_findings(gate)


def _existing(query_fn, plan_id, ref, source):
    tag = tag_for(plan_id, ref)
    return [r for r in query_fn(tag) if r.get("source") == source and tag in (r.get("tags") or [])]


def _settle(res, hits, status, id_by_ref):
    """Fold a ground-truth lookup into ``res``: 'found', 'ambiguous' or 'absent'."""
    if len(hits) > 1:
        res.update(status="refused", error="ambiguous_plan_ref",
                   detail="%d goals carry this plan-ref tag: %s"
                          % (len(hits), ", ".join(str(h.get("goal_id")) for h in hits)))
        return "ambiguous"
    if not hits:
        return "absent"
    res.update(status=status, goal_id=hits[0].get("goal_id"), aspiration=hits[0].get("asp_id"))
    id_by_ref[res["ref"]] = res["goal_id"]
    return "found"


def _landed_differences(resp, body, asp_id):
    """Warnings for an add that landed but is not what was sent or asked for."""
    out = []
    if resp.get("aspiration_id") and resp["aspiration_id"] != asp_id:
        out.append("filed into %s, not %s (the daemon rerouted the filing)"
                   % (resp["aspiration_id"], asp_id))
    stored = resp.get("goal") if isinstance(resp.get("goal"), dict) else {}
    for key in ("blocked_by", "origin_signal"):
        if stored and key in body and stored.get(key) != body[key]:
            out.append("%s stored as %r, sent %r" % (key, stored.get(key), body[key]))
    out.extend(str(w)[:300] for w in resp.get("warnings") or [])
    return out


def run(plan, *, add_fn, query_fn, source="world", dry_run=False, holds=None):
    """File ``plan`` and return the report dict.

    add_fn(asp_id, body, source, overrides) -> daemon response; raises on failure
    query_fn(tag) -> full goal rows (with source/asp_id/goal_id) carrying that tag
    holds: the Holds that remember unanswered adds (default: inert, nothing is held)
    """
    asp_id, plan_id = plan["aspiration"], plan["plan_id"]
    holds = holds or Holds()
    goals = merged_goals(plan)
    id_by_ref, results, halted = {}, {}, None

    for ref in topo_order(plan):
        goal = goals[ref]
        res = results[ref] = {"ref": ref}
        if halted:
            res.update(status="not-attempted", detail=halted)
            continue
        unresolved = [d for d in goal.get("blocked_by") or [] if d in goals and d not in id_by_ref]
        if unresolved and not dry_run:
            res.update(status="skipped-blocker",
                       detail="prerequisite without a goal id: " + ", ".join(unresolved))
            continue
        try:
            state = _settle(res, _existing(query_fn, plan_id, ref, source), "present", id_by_ref)
        except Exception as e:  # nothing is known about this goal, so file nothing
            res.update(status="failed", detail="lookup failed: " + _error_info(e)[2])
            halted = "run halted at %s: the store could not be asked; re-run to resume" % ref
            continue
        if state == "found" and not dry_run:
            holds.clear(ref)  # it exists, so there is nothing left to wait for
        if state != "absent":
            continue
        left = holds.remaining(ref)
        if left:
            res.update(status="held",
                       detail="an earlier add for this goal was sent and never answered, so it can "
                              "still land (guard-7374); not refiled for ~%d more min (record: %s)"
                              % (math.ceil(left / 60), holds.path))
            halted = "run halted at %s: re-run at a later iteration boundary, not in this turn" % ref
            continue
        if dry_run:
            res["status"] = "would-file"
            continue

        body = build_body(goal, plan_id, id_by_ref)
        why = goal.get("override_duplication")
        try:
            holds.start(ref)
        except OSError as e:
            res.update(status="failed",
                       detail="the write-ahead hold cannot be recorded, so nothing was sent: %s" % e)
            halted = "run halted at %s: %s is not writable" % (ref, holds.path)
            continue
        try:
            resp = add_fn(asp_id, body, source, {"Duplication": why} if why else None)
            gid = resp.get("goal_id") or (resp.get("goal") or {}).get("id")
            if not gid:
                raise ValueError("add-goal answered without a goal id")
        except Exception as e:
            kind, name, detail, found = _error_info(e)
            unanswered = getattr(e, "status", None) is None
            if not unanswered:
                holds.clear(ref)  # the daemon answered, so none of this add is still in flight
            if kind == "refused":
                res.update(status="refused", error=name or "refused", detail=detail, **found)
                if name in FATAL_REFUSALS:
                    halted = "run halted at %s: %s" % (ref, name)
                continue
            # The add may have landed: ask the store before saying anything else.
            try:
                state = _settle(res, _existing(query_fn, plan_id, ref, source), "landed", id_by_ref)
            except Exception as e2:
                res.update(status="failed",
                           detail="%s | the lookup afterwards failed too: %s" % (detail, _error_info(e2)[2]))
                halted = "run halted at %s: outcome unknown; re-run later to resume" % ref
                continue
            if state != "absent":
                holds.clear(ref)  # the goal is in the store, so the add is settled
            if state == "found":
                res["detail"] = "the add errored but the goal is in the store: " + detail
            elif state == "absent":
                res.update(status="failed", detail=detail)
                halted = ("run halted at %s: the add was not answered and may still land; re-run at "
                          "a later iteration boundary, not in this turn (guard-7374)" % ref
                          if unanswered else
                          "run halted at %s after a server error; re-run to resume" % ref)
            continue

        holds.clear(ref)
        res.update(status="filed", goal_id=gid, aspiration=resp.get("aspiration_id") or asp_id)
        id_by_ref[ref] = gid
        notes = _landed_differences(resp, body, asp_id)
        if notes:
            res["warnings"] = notes

    ordered = [results[g["ref"]] for g in plan["goals"]]
    return {"plan_id": plan_id, "aspiration": asp_id, "source": source, "dry_run": dry_run,
            "counts": dict(Counter(r["status"] for r in ordered)), "goals": ordered}


def exit_code(report):
    counts = report["counts"]
    if counts.get("refused") or counts.get("skipped-blocker"):
        return EXIT_REFUSED
    if counts.get("failed") or counts.get("held") or counts.get("not-attempted"):
        return EXIT_INTERRUPTED
    return EXIT_OK


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _daemon_add(asp_id, body, source, overrides):
    return _rt.aspirations_add_goal(asp_id, body, source=source, overrides=overrides)


def _daemon_query(tag):
    rows = json.loads(_rt.rt_call("GET", "/v1/aspirations/query", query={
        "goal_field_name": "tags", "goal_field_value": tag, "full": "true"}))
    if not isinstance(rows, list):
        raise ValueError("aspirations/query answered a %s, not a list" % type(rows).__name__)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="aspirations-file-goalset",
        description="File a planned, dependency-wired goal set into one aspiration, resumably.")
    ap.add_argument("plan", help="plan JSON file, or - for stdin")
    ap.add_argument("--source", choices=("world", "agent"), default="world")
    ap.add_argument("--dry-run", action="store_true",
                    help="validate the plan and look each goal up; write nothing")
    args = ap.parse_args(argv)

    try:
        raw = sys.stdin.read() if args.plan == "-" else Path(args.plan).read_text(encoding="utf-8")
        plan = json.loads(raw)
    except (OSError, ValueError) as e:
        print("aspirations-file-goalset: cannot read the plan: %s" % e, file=sys.stderr)
        return EXIT_INVALID
    errs = validate_plan(plan)
    if errs:
        print("aspirations-file-goalset: the plan is invalid, nothing was written:", file=sys.stderr)
        for e in errs:
            print("  - " + e, file=sys.stderr)
        return EXIT_INVALID

    os.environ.setdefault("RT_CURL_TIMEOUT", "300")
    report = run(plan, add_fn=_daemon_add, query_fn=_daemon_query, source=args.source,
                 dry_run=args.dry_run, holds=Holds(hold_path(plan["plan_id"])))
    print(json.dumps(report, indent=2))
    print("%s -> %s: %s" % (report["plan_id"], report["aspiration"],
                            ", ".join("%s=%d" % kv for kv in sorted(report["counts"].items()))),
          file=sys.stderr)
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
