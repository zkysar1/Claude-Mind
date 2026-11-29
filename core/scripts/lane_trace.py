#!/usr/bin/env python3
"""lane_trace.py - the PM-first lane trace in one call, and its claim-step advisory ().

THE RULE. An agent whose self.md carries the PM-first rule owes a trace when it takes a goal OUTSIDE
the lanes a standing strategic_focus directive boosts: a coordination-board post, BEFORE the claim,
that names the pick, where the scorer ranked it, the lane goal it passed over, the eligible count and
the verdict. The order was honor-system, and the board shows it slipping: traces posted after the
claim, and traces filed without the tag a tag-keyed reader joins on.

THREE ENTRY POINTS, all advisory-first (a refusal at the claim stalls the loop, so measure first):

  lane-trace.sh --goal <id> --verdict <V> --eligible <N> --why "<reason>" [--passed-over g-a,g-b] [--dry-run]
      Composes the MECHANICAL half of the trace from machine sources and posts it with the tags a
      tag-keyed reader joins on (pm-first-trace, the goal id, the agent), in the call that reads the clock:
        the pick           aspirations-query: title, aspiration, queue, and whether it is claimed yet
        the scorer         the verdict sidecar the selector writes: its top 5, its age, its banners
        the lane set       _focus_scope over team-state strategic_focus, read the way the selector reads
                           it (primary + secondary, one parse), so a trace and the scorer cannot
                           disagree about which goals the directive covers
        the partner hold   aspirations-query on each lane goal it names: claimed_by
      The JUDGEMENT half (verdict, eligible count, why) is the caller's, and a real post REFUSES without
      it: the rule asks the post to NAME them. The helper never decides EXHAUSTION or a lane share (the
      selector and the share instrument own those). The sidecar carries the scorer's top 5 only, so a
      lane goal ranked lower is invisible from here: the trace says so instead of implying a complete
      census, and --passed-over lets the caller name the lane goals it saw elsewhere.

  lane-trace.sh --advisory --goal-file -          (aspirations-claim.sh, post-claim; claim JSON on stdin)
      Prints ONE line when the claimed goal is outside the boosted lanes and this agent has no trace
      naming it on the board in the last 15 minutes. Silent in every other case. Skipped on a worker Body
      (it follows the scorer's pool; the rule is the loop seat's). Scoped to agents whose own self.md
      carries the rule: advising an agent that does not hold it is a false demand, and arming on a
      past trace would exempt exactly the agents that never trace. A source it needs and cannot read
      prints one WARN line, because a silently dead advisory is indistinguishable from a quiet one.
      Exit status is always 0.

  pickup_hint(goal_id, agent)                      (goal-pickup-coordination-check.py, BEFORE the claim)
      The same line for the same arming, from the probe the loop seat runs on the final pick in its own
      call before the claim, so the trace can still precede it (g-353-13607).
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _focus_scope  # noqa: E402  (one parser for every consumer of the directive's lane set)
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

TRACE_TAG = "pm-first-trace"
CHANNEL = "coordination"
POST_TYPE = "reasoning"
RECENT_MINUTES = 15
CALL_TIMEOUT_S = 8
GOAL_REF = "g-115-12043"
RULE_RE = re.compile(r"pm-first", re.I)


class LaneTraceError(Exception):
    """A source the trace cannot honestly be built without was unreadable."""


def _now():
    """Naive UTC: the clock the board and the verdict sidecar write, whatever TZ this process runs under."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _run(cmd, input_text=None, timeout=CALL_TIMEOUT_S, env=None):
    """Run a command from the project root. -> (rc, stdout, stderr); never raises."""
    try:
        p = subprocess.run(cmd, input=input_text, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, cwd=str(PROJECT_ROOT), env=env)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after %ss" % timeout
    except OSError as exc:
        return 127, "", str(exc)


def _script(name):
    return str(SCRIPT_DIR / name)


def _json(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _clip(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 3].rstrip() + "..."


def _parse_ts(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "")[:19])
    except ValueError:
        return None


def _as_list(value):
    if isinstance(value, str):
        return [value]
    return [str(v) for v in (value or [])]


# ---- sources ---------------------------------------------------------------------------------

def read_focus(run=_run):
    """-> (lanes, scope) from team-state strategic_focus, read the way goal-selector.load_strategic_focus
    reads it: a dict's primary + secondary, one _focus_scope.parse. No directive reads as no lanes; an
    UNREADABLE read raises, because those two must never look alike."""
    rc, out, err = run(bash_cmd(_script("team-state-read.sh"), "--field", "strategic_focus", "--json"))
    if rc != 0:
        raise LaneTraceError("strategic_focus unreadable (team-state-read rc=%s): %s" % (rc, _clip(err or out, 140)))
    try:
        sf = json.loads(out)
    except ValueError:
        raise LaneTraceError("strategic_focus read printed no JSON: %s" % _clip(out, 100))
    text = ""
    if isinstance(sf, dict):
        text = " ".join(str(sf.get(k) or "") for k in ("primary", "secondary")).strip()
    return _focus_scope.parse(text)


def _norm_goal(row):
    if not isinstance(row, dict):
        return None
    gid = row.get("id") or row.get("goal_id")
    if not gid:
        return None
    return {
        "id": str(gid),
        "title": str(row.get("title") or ""),
        "asp": str(row.get("asp_id") or row.get("aspiration_id") or ""),
        "source": str(row.get("source") or ""),
        "tags": _as_list(row.get("tags")),
        "status": str(row.get("status") or ""),
        "claimed_by": str(row.get("claimed_by") or ""),
        "claimed_at": str(row.get("claimed_at") or ""),
    }


def read_goal(goal_id, run=_run, full=True):
    """-> normalized goal dict, or None when the store gave no single record. The compact projection
    (full=False) is ~70x cheaper and carries asp_id but neither tags nor claimed_by."""
    cmd = bash_cmd(_script("aspirations-query.sh"), "--goal-field", "id", goal_id)
    if full:
        cmd.append("--full")
    rc, out, _ = run(cmd)
    if rc != 0:
        return None
    rows = _json(out)
    if isinstance(rows, dict):
        rows = [rows]
    for row in rows or []:
        g = _norm_goal(row)
        if g and g["id"] == goal_id:
            return g
    return None


def verdict_path(agent):
    from _paths import agent_state_dir
    return Path(agent_state_dir(agent)) / "scorer-verdict.json"


def read_verdict(agent):
    """-> (verdict dict | None, path | None). A missing or unreadable sidecar is None, never a guess."""
    try:
        path = verdict_path(agent)
    except Exception:  # noqa: BLE001 - an unresolvable agent dir is "no verdict", and compose says so
        return None, None
    try:
        data = _json(path.read_text(encoding="utf-8"))
    except OSError:
        return None, path
    return (data if isinstance(data, dict) else None), path


def inert_pool(verdict):
    """True when the selector's own INERT banner says none of the lane goals reached the ranked pool."""
    banners = (verdict or {}).get("banners") or {}
    texts = banners.get("strategic_focus") if isinstance(banners, dict) else None
    return any(isinstance(t, str) and "STRATEGIC-FOCUS INERT" in t and "ZERO of their goals reached the ranked pool" in t
               for t in texts or [])


def read_board(run, since, author):
    """-> the author's coordination-board rows since 'since', or None when the read FAILED.
    An empty read is rc 0 with no output; output that parses to no row is unreadable, not empty."""
    rc, out, _ = run(bash_cmd(_script("board-read.sh"), "--channel", CHANNEL,
                              "--since", since.strftime("%Y-%m-%dT%H:%M:%S"), "--author", author, "--json"))
    if rc != 0:
        return None
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{"):
            row = _json(line)
            if isinstance(row, dict):
                rows.append(row)
    if out.strip() and not rows:
        return None
    return rows


def holds_rule(agent):
    """True when this agent's own self.md names the PM-first rule. The rule is per-agent, so the
    advisory is too (see the module docstring for why a past trace is not the arming signal)."""
    from _paths import agent_dir
    try:
        text = (Path(agent_dir(agent)) / "self.md").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return False
    return RULE_RE.search(text) is not None


# ---- pure logic ------------------------------------------------------------------------------

def is_outside(goal, lanes, scope):
    """The goal is outside the boosted lanes. With no lane named there is nothing to be outside of."""
    return bool(lanes) and not _focus_scope.covers(goal["asp"], goal["tags"], lanes, scope)


def scope_note(goal, lanes, scope):
    """The clause that explains an outside verdict for a goal whose aspiration is a TAG-SCOPED lane, else ''.
    Without it '<goal> is outside the boosted lanes (..., asp-N, ...)' reads as a contradiction for a goal in asp-N."""
    want = (scope or {}).get(goal["asp"]) if goal["asp"] in (lanes or ()) else None
    if not want:
        return ""
    return (", where %s boosts only goals tagged %s and %s carries none of those tags"
            % (goal["asp"], " or ".join(sorted(want)), goal["id"]))


def holder_text(g, agent):
    if g["claimed_by"] and g["status"] == "in-progress":
        return "held by this agent" if g["claimed_by"] == agent else "held by %s" % g["claimed_by"]
    return "unclaimed (%s)" % (g["status"] or "status unknown")


def passed_over(pick_id, verdict, details, lanes, scope, named_ids=()):
    """-> (named, unread, not_lane).
    named: lane goals other than the pick, from the verdict's top 5 in rank order, then the ones the
    caller named. unread: ids whose record could not be read (lane membership unknown).
    not_lane: caller-named ids that are not in a boosted lane."""
    named, unread, not_lane, seen = [], [], [], {pick_id}
    for rank, row in enumerate((verdict or {}).get("top_5") or [], 1):
        gid = (row or {}).get("goal_id")
        if not gid or gid in seen:
            continue
        seen.add(gid)
        g = details.get(gid)
        if g is None:
            unread.append(gid)
        elif _focus_scope.covers(g["asp"], g["tags"], lanes, scope):
            named.append(dict(g, rank=rank, score=(row or {}).get("score")))
    for gid in named_ids:
        if gid in seen:
            continue
        seen.add(gid)
        g = details.get(gid)
        if g is None:
            unread.append(gid)
        elif _focus_scope.covers(g["asp"], g["tags"], lanes, scope):
            named.append(dict(g, rank=None, score=None))
        else:
            not_lane.append(gid)
    return named, unread, not_lane


def compose(ctx):
    """ctx -> (body, tags). Pure: every fact it prints is a field of ctx, none is fetched here."""
    pick, agent, now = ctx["pick"], ctx["agent"], ctx["now"]
    verdict, lanes = ctx["verdict"], sorted(ctx["lanes"])
    lines = [
        "PM-FIRST TRACE for %s (%s, %s, clock read in the call that posts this)."
        % (pick["id"], agent, now.strftime("%Y-%m-%d %H:%M:%SZ")),
        'PICK: %s "%s" (%s, %s queue), %s the boosted lanes (%s)%s.'
        % (pick["id"], _clip(pick["title"], 110), pick["asp"] or "aspiration unknown", pick["source"] or "unknown",
           "outside" if ctx["outside"] else "inside", ", ".join(lanes) or "none named",
           scope_note(pick, ctx["lanes"], ctx.get("scope")) if ctx["outside"] else ""),
    ]
    # claimed_by alone decides it: a claim made without --start leaves the goal pending, and a release or a
    # terminal status clears claimed_by, so a set claimed_by on a goal is a live claim whatever its status.
    if pick["claimed_by"]:
        lines.append("ORDER: the pick is ALREADY CLAIMED (claimed_by %s%s), so this trace comes AFTER the claim."
                     % (pick["claimed_by"], " at %s" % pick["claimed_at"] if pick["claimed_at"] else ""))
    else:
        lines.append("ORDER: the pick is unclaimed (%s) at post time, so this trace comes BEFORE the claim."
                     % (pick["status"] or "status unknown"))
    top = [(r or {}).get("goal_id") for r in (verdict or {}).get("top_5") or []]
    if verdict is None:
        lines.append("SCORER: no scorer verdict was readable on this box (%s), so the pick's rank is not known from here."
                     % (ctx.get("verdict_path") or "path unresolved"))
    else:
        where = ("rank %d of the verdict's top %d" % (top.index(pick["id"]) + 1, len(top))
                 if pick["id"] in top else "not in the verdict's top %d" % len(top))
        written = _parse_ts(verdict.get("ts"))
        age = "%d min old" % max(0, int((now - written).total_seconds() // 60)) if written else "age unknown"
        lines.append("SCORER: the pick is %s; the scorer's top is %s (score %s); verdict written %s (%s)."
                     % (where, verdict.get("top_goal_id"), verdict.get("top_score"), verdict.get("ts"), age))
    named, unread, not_lane = ctx["named"], ctx["unread"], ctx["not_lane"]
    if named:
        lines.append("LANE GOALS PASSED OVER (partner-hold read now):")
        for g in named:
            where = ("scorer rank %s, score %s" % (g["rank"], g["score"])) if g["rank"] else "named by the caller"
            lines.append('- %s "%s" (%s, %s, %s)' % (g["id"], _clip(g["title"], 90), g["asp"], where, holder_text(g, agent)))
    elif verdict is None:
        lines.append("LANE GOALS PASSED OVER: none named (no scorer verdict, and the caller named none).")
    else:
        lines.append("LANE GOALS PASSED OVER: none of the scorer's top %d is in a boosted lane (the verdict carries five "
                     "ranks only, so a lane goal ranked lower is not visible from here), and the caller named none."
                     % len(top))
    if unread:
        lines.append("NOT READ (record unreadable, lane membership unknown): %s." % ", ".join(unread))
    if not_lane:
        lines.append("NAMED BY THE CALLER BUT NOT IN A BOOSTED LANE: %s." % ", ".join(not_lane))
    banners = (verdict or {}).get("banners") or {}
    for key, label in (("lane_pin", "LANE PIN"), ("strategic_focus", "STRATEGIC-FOCUS BANNER")):
        texts = banners.get(key) if isinstance(banners, dict) else None
        if texts and isinstance(texts[0], str):
            lines.append("SELECTOR %s (opening): %s" % (label, _clip(texts[0], 220)))
    lines.append("ELIGIBLE LANE GOALS: %s." % (ctx["eligible"] or "<required to post: --eligible>"))
    lines.append("VERDICT: %s." % (ctx["verdict_text"] or "<required to post: --verdict>"))
    lines.append("WHY: %s" % (ctx["why"] or "<required to post: --why or --why-file>"))
    lines.append("SOURCES (%s): the pick, scorer, lane and partner-hold lines are read from the goal store, the "
                 "verdict sidecar and the strategic_focus directive at post time; ELIGIBLE, VERDICT and WHY are the caller's."
                 % GOAL_REF)
    return "\n".join(lines), [TRACE_TAG, pick["id"], agent]


def _in_window(row, lo, now):
    ts = _parse_ts(row.get("timestamp"))
    return ts is not None and lo <= ts <= now + timedelta(minutes=1)


def names_goal(row, goal_id):
    if goal_id in _as_list(row.get("tags")):
        return True
    return re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(goal_id), str(row.get("text") or "")) is not None


def is_trace(row):
    """A trace is a non-claim post tagged pm-first-trace, or whose text says PM-first: the tag alone
    misses the traces filed without it, which is half the reason this helper exists."""
    if str(row.get("type") or "") == "claim":
        return False                      # the claim announce names the goal and is not a trace
    if TRACE_TAG in _as_list(row.get("tags")):
        return True
    return RULE_RE.search(str(row.get("text") or "")) is not None


def advisory_line(goal, lanes, scope, agent, recent_rows, now, step="claim"):
    """-> the one advisory line, or None. Pure. step names where it prints: "claim" (after the claim) or
    "pickup" (the probe that names the pick before the claim)."""
    if not is_outside(goal, lanes, scope):
        return None                       # inside a boosted lane, or no directive: no trace owed
    lo = now - timedelta(minutes=RECENT_MINUTES)
    for r in recent_rows:
        if r.get("author") == agent and is_trace(r) and names_goal(r, goal["id"]) and _in_window(r, lo, now):
            return None
    head, order = (("[goal-pickup-coord]", "post it BEFORE the claim") if step == "pickup"
                   else ("[aspirations-claim]", "post it now"))
    return ("%s ADVISORY (%s): %s is outside the boosted lanes (%s)%s, and %s has no PM-first trace naming it "
            "on the coordination board in the last %d minutes. The rule puts the trace BEFORE the claim (owed while below "
            "the lane floor); %s: bash core/scripts/lane-trace.sh --goal %s --verdict <V> --eligible <N> "
            "--why \"<reason>\" (add --dry-run to read it first)."
            % (head, GOAL_REF, goal["id"], ", ".join(sorted(lanes)), scope_note(goal, lanes, scope), agent,
               RECENT_MINUTES, order, goal["id"]))


def owed_line(goal_id, agent, run, now, tags=None, step="claim"):
    """-> the advisory line owed for goal_id, or None; raises LaneTraceError when a source it needs is unreadable.
    tags: the record's own tags when the caller holds them (the compact projection omits them), None reads the full
    record. Cheapest checks first: with no lane or an in-lane pick the board is never read."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_focus = pool.submit(read_focus, run)
        f_goal = pool.submit(read_goal, goal_id, run, tags is None)
        lanes, scope = f_focus.result()
        goal = f_goal.result()
    if not lanes:
        return None
    if goal is None:
        raise LaneTraceError("the %s goal %s has no readable record" % ("claimed" if step == "claim" else "picked", goal_id))
    if tags is not None:
        goal["tags"] = _as_list(tags)
    if not is_outside(goal, lanes, scope):
        return None
    recent = read_board(run, now - timedelta(minutes=RECENT_MINUTES), agent)
    if recent is None:
        raise LaneTraceError("the coordination board was unreadable")
    return advisory_line(goal, lanes, scope, agent, recent, now, step)


# ---- commands --------------------------------------------------------------------------------

def run_advisory(args, agent, run, now):
    """-> the advisory line or None. Raises LaneTraceError when a source it needs is unreadable.
    Cheapest checks first: a worker or a non-holder costs no subprocess, an in-lane claim never reads the board."""
    if os.environ.get("BODY_WM_PATH") or not agent:
        return None
    if not holds_rule(agent):
        return None
    raw = sys.stdin.read() if args.goal_file in (None, "-") else Path(args.goal_file).read_text(encoding="utf-8")
    try:
        resp, _ = json.JSONDecoder().raw_decode(raw.lstrip())
    except ValueError:
        return None
    row = resp.get("goal") if isinstance(resp, dict) and isinstance(resp.get("goal"), dict) else resp
    gid = (row.get("id") or row.get("goal_id")) if isinstance(row, dict) else None
    if not gid:
        return None
    # the claim response carries the stored record's own tags, so the cheap projection is enough
    return owed_line(gid, agent, run, now, tags=_as_list(row.get("tags")))


def pickup_hint(goal_id, agent, tags=None, run=None, now=None):
    """-> the line for goal-pickup-coordination-check.py, or None; raises LaneTraceError like owed_line.
    Armed like the claim advisory: the loop seat only (never a worker Body) and rule holders only."""
    if os.environ.get("BODY_WM_PATH") or not agent or not holds_rule(agent):
        return None
    if run is None:
        run = functools.partial(_run, env=dict(os.environ, MIND_AGENT=agent))
    return owed_line(goal_id, agent, run, now or _now(), tags=tags, step="pickup")


def run_trace(args, agent, run, now, out=print, err=None):
    """Compose (and, unless --dry-run, post) the trace. Returns a process exit code."""
    err = err or (lambda m: print(m, file=sys.stderr))
    if not args.goal or not agent:
        err("[lane-trace] --goal is required, and the agent comes from --agent or MIND_AGENT")
        return 2
    why = (args.why or "").strip()
    if not why and args.why_file:
        why = Path(args.why_file).read_text(encoding="utf-8").strip()
    named_ids = [g.strip() for g in (args.passed_over or "").split(",") if g.strip()]
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_focus = pool.submit(read_focus, run)
        f_pick = pool.submit(read_goal, args.goal, run)
        lanes, scope = f_focus.result()
        pick = f_pick.result()
    if pick is None:
        raise LaneTraceError("the pick %s has no readable record (aspirations-query)" % args.goal)
    verdict, vpath = read_verdict(agent)
    ids = [(r or {}).get("goal_id") for r in (verdict or {}).get("top_5") or []] + named_ids
    ids = sorted({i for i in ids if i and i != args.goal})
    details = {}
    if ids:
        with ThreadPoolExecutor(max_workers=5) as pool:
            for gid, g in zip(ids, pool.map(lambda i: read_goal(i, run), ids)):
                details[gid] = g
    named, unread, not_lane = passed_over(args.goal, verdict, details, lanes, scope, named_ids)
    eligible = (args.eligible or "").strip()
    if eligible:
        eligible += " (stated by the caller; this call does not count lane goals)"
    elif verdict is not None and inert_pool(verdict):
        eligible = ("0 in this box's ranked pool (the selector's own INERT banner, verdict written %s); a lane goal a "
                    "partner holds or that was filtered upstream is absent from it by design" % verdict.get("ts"))
    outside = is_outside(pick, lanes, scope)
    ctx = {"pick": pick, "agent": agent, "now": now, "verdict": verdict, "verdict_path": vpath, "lanes": lanes,
           "scope": scope, "outside": outside, "named": named, "unread": unread, "not_lane": not_lane, "eligible": eligible,
           "verdict_text": (args.verdict or "").strip(), "why": why}
    body, tags = compose(ctx)
    missing = [flag for flag, val in (("--verdict", ctx["verdict_text"]), ("--eligible", eligible), ("--why", why)) if not val]
    why_not = ("no strategic_focus lane is named" if not lanes else "%s is inside the boosted lanes" % args.goal)
    if args.dry_run:
        out("[lane-trace] DRY RUN: nothing posted.")
        out("CHANNEL: %s  TYPE: %s  TAGS: %s" % (CHANNEL, POST_TYPE, ",".join(tags)))
        out("---")
        out(body)
        out("---")
        if missing:
            out("[lane-trace] a real post still needs: %s" % ", ".join(missing))
        if not outside:
            out("[lane-trace] %s, so no trace is owed; a real post needs --allow-in-lane" % why_not)
        return 0
    if missing:
        err("[lane-trace] REFUSED: the rule asks the post to name the verdict, the eligible count and the reason; "
            "missing: %s (run with --dry-run to read the rest first)" % ", ".join(missing))
        return 2
    if not outside and not args.allow_in_lane:
        err("[lane-trace] REFUSED: %s, so no trace is owed (--allow-in-lane posts one anyway)" % why_not)
        return 3
    rc, stdout, stderr = run(bash_cmd(_script("board-post.sh"), "--channel", CHANNEL, "--type", POST_TYPE,
                                      "--tags", ",".join(tags)), input_text=body + "\n")
    if rc != 0:
        err("[lane-trace] board-post failed (rc=%s): %s" % (rc, _clip(stderr or stdout, 200)))
        return 1
    out("POSTED %s" % (stdout.strip().splitlines()[-1] if stdout.strip() else "(no id printed)"))
    return 0


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(
        prog="lane-trace.sh",
        description="Compose and post the PM-first lane trace in one call, or print the claim-step advisory.")
    ap.add_argument("--goal", help="the goal the trace is for")
    ap.add_argument("--agent", help="default: MIND_AGENT")
    ap.add_argument("--verdict", help="the lane verdict in the rule's own words (EXHAUSTION, NON-COMPLIANCE, or what was measured)")
    ap.add_argument("--eligible", help="the eligible lane goal count, as measured by the caller")
    ap.add_argument("--why", help="why this unit goes first")
    ap.add_argument("--why-file", help="read --why from a file")
    ap.add_argument("--passed-over", help="comma-separated lane goal ids the caller passed over that the scorer's top 5 does not show")
    ap.add_argument("--dry-run", action="store_true", help="print the trace and its tags, post nothing")
    ap.add_argument("--allow-in-lane", action="store_true", help="post even when the pick is inside a boosted lane")
    ap.add_argument("--advisory", action="store_true", help="claim-step mode: print one line or nothing, exit 0")
    ap.add_argument("--goal-file", help="advisory mode: the claim response JSON ('-' or absent = stdin)")
    args = ap.parse_args(argv)
    agent = args.agent or os.environ.get("MIND_AGENT")
    if agent:
        run = functools.partial(run, env=dict(os.environ, MIND_AGENT=agent))   # every script it calls resolves the agent from this
    now = _now()
    if args.advisory:
        try:
            line = run_advisory(args, agent, run, now)
        except Exception as exc:  # noqa: BLE001 - an advisory must never cost a claim
            print("[aspirations-claim] WARN: lane-trace advisory skipped (%s: %s)" % (type(exc).__name__, _clip(exc, 160)))
            return 0
        if line:
            print(line)
        return 0
    try:
        return run_trace(args, agent, run, now)
    except LaneTraceError as exc:
        print("[lane-trace] %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
