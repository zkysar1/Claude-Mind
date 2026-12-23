#!/usr/bin/env python3
"""scorer-verdict-gate.py — Scorer Sovereignty Layer B claim chokepoint ().

The claim wrapper (aspirations-claim.sh) calls this gate BEFORE the daemon
claim POST. It reads the per-agent scorer-verdict sidecar written by
goal-selector.py (write_scorer_verdict) and refuses an UNSANCTIONED divergence
from the scorer's fresh top pick: claiming a goal that is NOT top_goal_id
requires a --deviation <code> drawn from a CLOSED enum, each mapping to a
sanctioned divergence path already present in aspirations-select.

Design precedents:
  - capability-gate.py  — closed-enum match + audit-on-match, educational deny.
  - schedule-wakeup-gate.py — fail-closed PreToolUse chokepoint with a deny
    message that teaches the correct pattern.
  - This gate is the STRUCTURAL half of Scorer Sovereignty; zeta shipped the
    ADVISORY half (g-115-2805, emit_directive_honor_banner). The advisory
    banner nudges; this gate refuses.

FAIL-OPEN is the load-bearing safety property: a MISSING, MALFORMED, or STALE
verdict all ALLOW without validation. A broken or slow selector must never
wedge claiming — the worst case of a verdict-write failure is that the gate
simply does not run this iteration. Only a FRESH verdict carrying a known
top_goal_id can produce a deny.

THE WALK'S OWN RECORD CAN SANCTION A DIVERGENCE (g-375-133). A worker Body
claims the first row its select-walk kept, and the walk drops, before its cut,
every row a worker can never take (a reducer-only skill, a structural
no_claim). When the scorer's top pick is one of those, the kept row is not the
top, so this gate refused the worker's first claim, and its deny said to claim
the top instead. Measured on the zc Bodies over 2026-10-03..05: the Body then
read that top in full, tried to claim it (refused no_claim), reloaded
aspirations-select and re-claimed its own pick with a code, 8 to 26 minutes per
block. So when NO code is given and this session's fresh select census names
this same top as dropped and the claimed goal as kept, the claim is a
sanctioned self-abstention, logged as an override like any other. Every other
divergence is refused exactly as before.

A YIELD BINDS THE CLAIM AS WELL AS THE SKIP (g-375-182). The walk's pace forecast tells a session
a yielded HIGH row is "not yours to claim", and the sanction above only ever let it SKIP one. On
2026-10-13 session 3d8d22fa claimed g-335-1783 14 s after its own armed walk listed it at k=1 with
decision yield: the claim was the scorer's top, `claimed == top` returned top_pick_match before the
census was read, and the gate had an accept path for skipping a yielded top and no refuse path for
claiming one. So a claim of a goal this session's FRESH census lists with decision yield is refused,
whether or not it is the top and whatever code it carries, ahead of the top_pick_match return. Fresh
means the verdict's own window, on the census's own UTC clock: the other census row (g-115-817)
claimed 33 minutes after its walk, against a stale verdict, and a refusal on a walk that old would
hold a claim behind a queue the walk no longer describes. The one way past is `force-override`
(audited): a yield is a forecast, and a directive that tasks the goal to this session outranks it.
The deny names the walk and the row it kept instead, never "claim the top", which is what sent
the Bodies of g-375-133 chasing a goal they could not take.

A CLAIM THE CALLER ALREADY HOLDS IS A RESUME, NOT A SELECTION (g-374-2838). A Mind compacted
mid-job claimed its own in-progress goal again while the scorer's top was a recurring report, this
gate refused, and the Mind dropped the job. So before either refusal above the gate asks whether
the goal's record shows THIS session's claim, in progress (goal-store-resolve.py --still-mine
answers "held"), and passes it when it does. Any other answer, or a failed read, leaves the
refusal standing.

THE REDUCER'S OWN POLICY PICK HAS A CODE OF ITS OWN (g-306-759). With enough live workers the
reducer selection policy hoists reducer-only work, and yields that slot to any prior hoist. A
reducer taking its nominee over the hoisted top had no code for it and used force-override. The
`reducer-policy` code holds only when this session's own selector run (reducer-policy.json in its
session dir) named the claimed goal under prefer-reducer-only inside the verdict's window. It
logs as a pass, not an override, and the firing names the policy. Any other use is refused.

Verdict schema (written by goal-selector.write_scorer_verdict):
  {"top_goal_id": str, "top_score": float, "ts": "YYYY-MM-DDTHH:MM:SS", "sid": str,
   "top_5": [{"goal_id": str, "score": float}, ...], "candidate_ids": [str, ...]}
This gate reads top_goal_id and ts; always-run-lane.py reads sid and candidate_ids.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Closed set of sanctioned deviation codes. A claim of a goal OTHER than the
# scorer's fresh top pick MUST name exactly one. Each corresponds to a
# divergence path aspirations-select already sanctions:
VALID_DEVIATION_CODES = (
    "first-action",       # first-iteration handoff override (select Phase 2 First-Action)
    "partner-claim",      # scorer top is partner.in_flight — dropped by the partner filter
    "guardrail-forbids",  # a cross-cutting guardrail forbids the top goal now (Phase 2.27)
    "self-abstention",    # capability mismatch — abstained past the top goal (Phase 2.55)
    "blocker-gate",       # top goal blocked by infra / known-blocker probe (Phase 2.5b)
    "meta-tiebreaker",    # meta-strategy re-sort/adjustment chose a different top (Phase 2.05/2.07)
    "precondition-fail",  # top goal's string/structured precondition not met (Precondition Gate)
    "cross-agent",        # deliberately claiming a cross-lane / foreign-world goal
    "no-goals-rebound",   # verdict names goals since gone; rebound to a live candidate
    "force-override",     # explicit force escape hatch — audited, last resort
    "always-run-lane",    # always-run-lane.sh pinned an opted-in, due, candidate goal ()
    "reducer-policy",     # a nominee of this session's own reducer selection run, checked ()
)

FRESHNESS_MINUTES = 10
TS_FMT = "%Y-%m-%dT%H:%M:%S"

#  — gate-telemetry identity. MUST match an `id` in
# core/config/gates.yaml or gate-retirement-eval / gate-stats cannot see this
# gate's firings (see _gate_log.log's docstring, and the `instrumented` field).
GATE_ID = "scorer-sovereignty-claim-gate"

# : the walk record this gate may read, and the code it sanctions. The
# name is worker_execute.SELECT_CENSUS_FILENAME, pinned equal by a test; the gate
# does not import that module on the claim path.
SELECT_CENSUS_FILENAME = "select-census.json"
WALK_DROPPED_CODE = "self-abstention"
# : the walk's SECOND sanction. A slow session's walk leaves a HIGH top to
# faster sessions when its pace forecast says they finish it sooner, and records
# that as scorer_top_yielded. A code of its own, never self-abstention, so the
# override audit can tell a measured hand-off from a capability mismatch. The
# reducer's pace walk (pace_forecast.py walk, ) writes the same census.
WALK_YIELDED_CODE = "pace-yield"
# : the one code that claims past a yield (audited, like any override).
YIELD_OVERRIDE_CODE = "force-override"
# : the one code checked against a record, and that record. The filename is
# goal-selector's REDUCER_POLICY_RECORD_FILENAME and the branch is reducer_selection_policy's
# BRANCH_PREFER_REDUCER_ONLY, both pinned equal by a test.
REDUCER_POLICY_CODE = "reducer-policy"
REDUCER_POLICY_RECORD_FILENAME = "reducer-policy.json"
REDUCER_POLICY_BRANCH = "prefer-reducer-only"

# Every branch of _classify maps to exactly one _gate_log decision, chosen by
# the branch's OBSERVABLE CONTROL-FLOW EFFECT AT THE CALLER (guard-1743), not
# by local intent. The caller is aspirations-claim.sh: `exit 2` aborts the
# claim; every other rc proceeds to the daemon claim POST.
#   block     -> caller aborts the claim (rc 2)
#   pass      -> gate validated the claim and approved it (claim proceeds)
#   override  -> gate validated and allowed a NAMED bypass (--deviation <code>)
#   fail_open -> gate could not validate at all; claim proceeds unchecked
#
# WHY EVERY BRANCH LOGS (guard-502; guard-2293 names the defect): before this,
# the ONLY branch leaving a trace was the sanctioned deviation, written to the
# per-agent execution diary. An escape-path-only record is not gate telemetry —
# blocks that STOOD and every ordinary PASS were invisible, so this gate's
# false-positive ratio count(override)/(block+override) was unmeasurable.
# Measured 2026-09-06: the diary carrier does not aggregate across Bodies
# either — alpha's store copy held 0 of its 70 scorer_override rows while being
# FRESHER than the local copy (a cross-Body last-writer-wins clobber), so 82%
# of the fleet's abstention signal was invisible to the only fleet-wide reader.
DECISION_BY_PATH = {
    "no_verdict":             "fail_open",
    "malformed_verdict":      "fail_open",
    "stale_verdict":          "fail_open",
    "path_resolution_failed": "fail_open",
    "top_pick_match":         "pass",
    "unsanctioned_deviation": "block",
    "sanctioned_deviation":   "override",
    "walk_dropped_top":       "override",   # the walk's census is the named bypass
    "walk_yielded_top":       "override",   # the same census, its pace-forecast yield
    "claimed_yielded_goal":   "block",      # a claim of a goal that census yielded ()
    "resume_held_claim":      "pass",       # a goal this session already holds ()
    "reducer_policy_pick":    "pass",       # this session's own policy run nominated it ()
    "unverified_reducer_policy": "block",   # that code without such a record
}


def _parse_ts(raw):
    """Parse the naive verdict timestamp. Returns a datetime, or None if absent
    or unparseable (which the caller treats as stale -> fail-open)."""
    if not raw:
        return None
    try:
        return datetime.strptime(str(raw).strip(), TS_FMT)
    except (ValueError, TypeError):
        return None


def _deny_message(claimed, top, code):
    enum = " ".join(VALID_DEVIATION_CODES)
    if code:
        head = (f"scorer-sovereignty: claiming {claimed} diverges from the scorer's "
                f"top pick {top}, and --deviation '{code}' is not a recognized code.")
    else:
        head = (f"scorer-sovereignty: claiming {claimed} diverges from the scorer's "
                f"top pick {top} without a --deviation code.")
    return (
        f"{head}\n"
        f"A claim that is NOT the scorer's top pick requires --deviation <code> "
        f"from the closed set:\n  {enum}\n"
        f"Pick the code matching WHY you diverge (see the sanctioned-deviation "
        f"phases in aspirations-select), or claim the top pick {top} instead.\n"
        f"If {claimed} genuinely SHOULD rank first, the fix is to tune the scoring "
        f"weights in meta/goal-selection-strategy.yaml — change the scorer, do not "
        f"route around it."
    )


def _walk_dropped_top(census, top, claimed, now, freshness_minutes=FRESHNESS_MINUTES,
                      flag="scorer_top_dropped"):
    """True when this session's select census shows its walk DROPPED `top` (the
    verdict's top pick) before the cut and KEPT `claimed` (g-375-133).

    Every condition must hold, or the ordinary deny stands. The census must name
    the same top as the verdict: a later bare selector run that moved the top is
    a different ranking from the one the walk judged. It must record that top as
    dropped, list `claimed` among its kept rows, and be no older than the
    verdict's own freshness window. `now` is naive UTC, the census's clock.

    Any kept row passes, not only the first: the worker loop has the Body take
    the first kept row it can, skipping one a partner already holds, and this
    gate cannot see a partner's in-flight set.

    `flag` names WHICH drop: scorer_top_dropped (a row this worker can never
    take) or scorer_top_yielded (a HIGH row its pace forecast left to faster
    workers, g-375-152). Every other condition is the same for both.
    """
    if not isinstance(census, dict) or census.get("scorer_top") != top:
        return False
    if census.get(flag) is not True:
        return False
    rows = census.get("rows")
    if not isinstance(rows, list) or claimed not in {
            r.get("goal_id") for r in rows if isinstance(r, dict)}:
        return False
    ts = _parse_ts(census.get("ts"))
    return ts is not None and (now - ts) <= timedelta(minutes=freshness_minutes)


def _yielded_by_walk(census, claimed, now, freshness_minutes=FRESHNESS_MINUTES):
    """The census's forecast entry when this session's fresh walk listed `claimed` with decision
    yield, else None (g-375-182).

    The same freshness test as _walk_dropped_top, on the same clock: `now` is naive UTC, the
    census's. A census with no `forecasts` list (a walk that forecast nothing, or one written
    before the forecast existed) names no yield, so this refuses nothing it did not always allow.
    """
    if not isinstance(census, dict):
        return None
    ts = _parse_ts(census.get("ts"))
    if ts is None or (now - ts) > timedelta(minutes=freshness_minutes):
        return None
    forecasts = census.get("forecasts")
    if not isinstance(forecasts, list):
        return None
    for entry in forecasts:
        if (isinstance(entry, dict) and entry.get("goal_id") == claimed
                and entry.get("decision") == "yield"):
            return entry
    return None


def _yield_deny_message(claimed, entry, census):
    """The deny for a claim of a goal the session's own fresh walk yielded: it names the walk
    and the way on, and never says to claim the top (g-375-133 measured where that leads)."""
    kept = [r.get("goal_id") for r in (census.get("rows") or [])
            if isinstance(r, dict) and r.get("goal_id")]
    pace = census.get("pace") if isinstance(census.get("pace"), dict) else {}
    fast, own = entry.get("fast_finish_hours"), pace.get("own_pace_hours")
    verdict = f"k={entry.get('k')}"
    if fast is not None:
        verdict += f", faster sessions finish it in {fast} h"
        if own is not None:
            verdict += f" against {own} h here"
    way_on = (f"Claim a row that walk kept (the first is {kept[0]}), or run the walk again if "
              f"the queue has changed" if kept else "That walk kept no row, so run it again")
    return (
        f"scorer-sovereignty: {claimed} was left to faster sessions by your own pace walk "
        f"({SELECT_CENSUS_FILENAME} at {census.get('ts')} UTC; {verdict}), and a yield binds "
        f"the claim as well as the skip (g-375-182).\n"
        f"{way_on}: it re-measures, and a goal it no longer yields is yours.\n"
        f"A directive that tasks {claimed} to you is the one reason to claim past a yield: "
        f"--deviation {YIELD_OVERRIDE_CODE} (audited)."
    )


def _policy_nominated(record, claimed, now, freshness_minutes=FRESHNESS_MINUTES):
    """True when this session's fresh reducer-policy run nominated `claimed` ().

    `record` is the selector's reducer-policy.json and `now` the verdict's local clock, which
    is the clock the selector stamps it with."""
    if not isinstance(record, dict) or record.get("branch") != REDUCER_POLICY_BRANCH:
        return False
    nominees = record.get("nominees")
    if not isinstance(nominees, list) or claimed not in nominees:
        return False
    ts = _parse_ts(record.get("ts"))
    return ts is not None and (now - ts) <= timedelta(minutes=freshness_minutes)


def _policy_deny_message(claimed, top):
    return (
        f"scorer-sovereignty: --deviation {REDUCER_POLICY_CODE} does not hold for {claimed}: "
        f"this session's own selector run did not name it as a reducer-policy nominee in the "
        f"last {FRESHNESS_MINUTES} minutes ({REDUCER_POLICY_RECORD_FILENAME}).\n"
        f"Run the selector again, claim the scorer top {top}, or use the code that says why "
        f"you diverge."
    )


def _classify(verdict, claimed_goal_id, deviation_code, now,
              freshness_minutes=FRESHNESS_MINUTES, census=None, census_now=None,
              held=None, reducer_policy=None):
    """Pure branch classifier (no I/O) — the SINGLE source of branch truth.

    Returns (decision_path, exit_code, message, override_event):
      decision_path  : stable label, a key of DECISION_BY_PATH — the gate's
                       telemetry discriminator (guard-502: every branch emits a
                       UNIQUE label, so no two branches are conflated in the
                       firing log)
      exit_code      : 0 = allow, 2 = deny
      message        : educational deny text on exit 2, else ""
      override_event : dict to record to the diary on a SANCTIONED deviation,
                       else None

    FAIL-OPEN: a non-dict/missing verdict, a verdict with no top_goal_id, or a
    stale/unparseable-timestamp verdict all allow. Only a FRESH verdict with a
    known top pick can deny.

    `census` is this session's select-walk census and `census_now` the naive
    UTC time it is aged against (g-375-133). With no census, or no `census_now`
    to age it by, the walk check never passes and every branch decides as it
    did before the census existed: the census is never aged on `now`, the
    verdict's local clock. A fresh census that lists the claimed goal with
    decision yield refuses the claim BEFORE the top_pick_match test (g-375-182).

    `held` is a zero-argument callable answering whether the caller already
    holds the claimed goal (g-374-2838). It is asked only where the gate would
    otherwise refuse, so an allowed claim costs no read.

    `reducer_policy` is this session's reducer-policy record, read only when
    the code is `reducer-policy` (g-306-759).

    `evaluate` below is a 3-tuple facade over this function; the branch logic
    lives here ONCE so the telemetry label and the decision cannot drift apart.
    """
    if not isinstance(verdict, dict):
        return "no_verdict", 0, "", None
    top = str(verdict.get("top_goal_id") or "").strip()
    if not top:
        return "malformed_verdict", 0, "", None  # no top pick -> fail-open

    ts = _parse_ts(verdict.get("ts"))
    if ts is None or (now - ts) > timedelta(minutes=freshness_minutes):
        return "stale_verdict", 0, "", None  # stale/unparseable -> fail-open

    claimed = str(claimed_goal_id or "").strip()
    code = str(deviation_code or "").strip()
    yielded = (_yielded_by_walk(census, claimed, census_now, freshness_minutes)
               if census_now is not None else None)
    if yielded is not None:
        # A yield binds the claim (). This sits ahead of the top_pick_match return,
        # which would otherwise accept the yielded top itself. Only the audited override
        # passes, and it is a sanctioned deviation like any other.
        if code == YIELD_OVERRIDE_CODE:
            return ("sanctioned_deviation", 0, "",
                    {"claimed": claimed, "scorer_top": top, "code": code})
        if held is not None and held():
            return "resume_held_claim", 0, "", None
        return "claimed_yielded_goal", 2, _yield_deny_message(claimed, yielded, census), None

    if claimed == top:
        # Happy path: claiming the scorer's top pick, no flag needed. This is
        # the branch guard-2293 names — it used to leave NO trace at all, which
        # is precisely what made this gate's FP ratio unmeasurable.
        return "top_pick_match", 0, "", None

    if not code and census_now is not None and _walk_dropped_top(
            census, top, claimed, census_now, freshness_minutes):
        # The walk dropped the top as a row this worker can never take and kept
        # this one: a sanctioned self-abstention, with the walk as its evidence.
        return ("walk_dropped_top", 0, "",
                {"claimed": claimed, "scorer_top": top, "code": WALK_DROPPED_CODE})
    if not code and census_now is not None and _walk_dropped_top(
            census, top, claimed, census_now, freshness_minutes, flag="scorer_top_yielded"):
        # The walk left the HIGH top to faster workers who finish it sooner and
        # kept this one (): sanctioned, under its own code.
        return ("walk_yielded_top", 0, "",
                {"claimed": claimed, "scorer_top": top, "code": WALK_YIELDED_CODE})
    if code == REDUCER_POLICY_CODE:
        # : this code is a claim about the caller's own selection run, so it is
        # checked against that run's record instead of being taken on trust.
        if _policy_nominated(reducer_policy, claimed, now, freshness_minutes):
            return "reducer_policy_pick", 0, "", None
        if held is not None and held():
            return "resume_held_claim", 0, "", None
        return "unverified_reducer_policy", 2, _policy_deny_message(claimed, top), None
    if not code or code not in VALID_DEVIATION_CODES:
        if held is not None and held():
            return "resume_held_claim", 0, "", None
        return "unsanctioned_deviation", 2, _deny_message(claimed, top, code), None

    # Sanctioned divergence — allow, and hand back the event to record for the
    # Layer C audit (filterable via `execution-diary read --entry-type scorer_override`).
    return ("sanctioned_deviation", 0, "",
            {"claimed": claimed, "scorer_top": top, "code": code})


def evaluate(verdict, claimed_goal_id, deviation_code, now,
             freshness_minutes=FRESHNESS_MINUTES, census=None, census_now=None,
             held=None, reducer_policy=None):
    """Pure decision core (no I/O) — 3-tuple facade over `_classify`.

    Returns (exit_code, message, override_event). Kept at three elements
    deliberately: this is the long-standing public shape with existing call
    sites and tests, and widening it would be churn with no behavioural gain.
    Callers that need the telemetry label call `_classify` directly.
    """
    _path, exit_code, message, override_event = _classify(
        verdict, claimed_goal_id, deviation_code, now, freshness_minutes,
        census=census, census_now=census_now, held=held, reducer_policy=reducer_policy)
    return exit_code, message, override_event


def _load_verdict(path):
    """Read + parse the verdict sidecar. Any error -> None (fail-open)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def _load_census(explicit_path, agent):
    """This session's select-walk census (), or None.

    Anything missing or unreadable is simply no walk evidence: the gate then
    decides exactly as it did before the census existed, so a failure here can
    never allow a claim the gate used to refuse."""
    return _load_session_doc(explicit_path, agent, SELECT_CENSUS_FILENAME)


def _load_session_doc(explicit_path, agent, filename):
    """A JSON object from this session's dir (or `explicit_path`), or None on any failure."""
    try:
        if explicit_path:
            path = Path(explicit_path)
        else:
            sid = os.environ.get("MIND_SID", "")
            if not sid:
                return None
            os.environ.setdefault("MIND_AGENT", agent)
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from _paths import agent_session_dir
            path = agent_session_dir(agent, sid) / filename
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _held_by_this_session(goal_id, source):
    """True when the goal's record shows THIS session's claim, in progress.

    Asks goal-store-resolve.py --still-mine, the one reader of that fact, and
    only its "held" answer counts. No session id, a failed read or any other
    verdict is False, so the gate refuses as it did before (g-374-2838)."""
    sid = os.environ.get("MIND_SID", "").strip()
    if not sid:
        return False
    cmd = [sys.executable, str(Path(__file__).resolve().parent / "goal-store-resolve.py"),
           "--goal", goal_id, "--sid", sid, "--still-mine"]
    if source:
        cmd += ["--source", source]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=90).stdout
        return json.loads(out.strip().splitlines()[-1]).get("verdict") == "held"
    except Exception:
        return False


def _log_override(event, agent):
    """Best-effort scorer_override diary entry on a sanctioned deviation.
    FAIL-OPEN — a diary-log failure MUST NOT block the (already sanctioned)
    claim. execution-diary.sh is direct-python (local file append), so this is
    cheap and never spawns the daemon."""
    try:
        diary_sh = Path(__file__).resolve().parent / "execution-diary.sh"
        content = (f"scorer-override: claimed {event['claimed']} over scorer top "
                   f"{event['scorer_top']} (deviation={event['code']})")
        payload = json.dumps({
            "entry_type": "scorer_override",
            "content": content,
            "goal_id": event["claimed"],
        })
        env = dict(os.environ)
        if agent:
            env["MIND_AGENT"] = agent
        from _runtime_bash import bash_cmd  # guard-580 + guard-581
        subprocess.run(
            bash_cmd(diary_sh, "append"),
            input=payload, text=True, capture_output=True, timeout=15, env=env,
        )
    except Exception:
        pass  # audit log is best-effort; the deviation is already sanctioned


def _log_gate_firing(decision_path, agent, claimed, top, code):
    """Best-effort gate-telemetry firing (). NEVER raises.

    Routes through the shared `_gate_log` component rather than a gate-local
    file, so every firing reaches the gate-firings store and is flushed
    fleet-wide by gate-firings-flush.sh — the aggregating carrier the per-agent
    execution diary is not.

    NOTE for anyone verifying this on an own-cloud box: _gate_log routes the hot
    path to a MACHINE-LOCAL SPOOL, so reading the shared store directly yields a
    false "gate telemetry is dead" (guard-4040). Verify via the spool, or after
    a gate-firings-flush.sh run.
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import _gate_log
        policy = ({"policy": "reducer_selection_policy"}  # the audit row names it ()
                  if decision_path == "reducer_policy_pick" else {})
        _gate_log.log(
            GATE_ID,
            DECISION_BY_PATH.get(decision_path, "fail_open"),
            caller="aspirations-claim.sh",
            trigger_matched=decision_path,
            # `extra` and NOT `payload`: _gate_log stores `extra` VERBATIM but
            # reduces `payload` to a `payload_hash`, so anything a consumer must
            # READ has to travel here. `scorer_top` is the whole point — it is
            # the goal the selector ranked first and this Body did not take, and
            # a hash of it answers no question anyone will ask.
            extra={
                "decision_path": decision_path,
                "claimed": claimed,
                "scorer_top": top,
                "deviation": code or None,
                **policy,
            },
            override_reason=(
                code or None) if DECISION_BY_PATH.get(decision_path) == "override" else None,
            agent_name=agent or None,
        )
    except Exception:
        pass  # telemetry is best-effort; it must never affect the claim


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Scorer Sovereignty Layer B claim gate (g-115-2812)")
    ap.add_argument("--agent", required=True)
    ap.add_argument("--goal-id", required=True)
    ap.add_argument("--deviation", default="")
    ap.add_argument("--verdict-file", default="",
                    help="explicit verdict path (tests); default resolves via _paths")
    ap.add_argument("--census-file", default="",
                    help="explicit select census path (tests); default resolves "
                         "this session's via _paths and MIND_SID")
    ap.add_argument("--source", default="",
                    help="the claim's --source (world|agent): the store the held check reads")
    ap.add_argument("--reducer-policy-file", default="",
                    help="explicit reducer-policy record path (tests); default resolves "
                         "this session's")
    args = ap.parse_args(argv)

    # Resolve the verdict sidecar. --agent is authoritative for path resolution:
    # seed MIND_AGENT so the lazy _paths import never hits the unset-agent exit.
    if args.verdict_file:
        verdict_path = Path(args.verdict_file)
    else:
        os.environ.setdefault("MIND_AGENT", args.agent)
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from _paths import agent_state_dir  # lazy: only the CLI path needs it (SSOT for AGENTS_PARENT_DIR)
            verdict_path = agent_state_dir(args.agent) / "scorer-verdict.json"
        except Exception:
            # cannot resolve the path -> fail-open (allow). Still a BRANCH, so
            # it emits its own firing (guard-502) — an unresolvable verdict path
            # is exactly the silent degradation telemetry should surface.
            _log_gate_firing("path_resolution_failed", args.agent,
                             args.goal_id, None, args.deviation)
            return 0

    verdict = _load_verdict(verdict_path)
    decision_path, exit_code, message, override_event = _classify(
        verdict, args.goal_id, args.deviation, datetime.now(),
        census=_load_census(args.census_file, args.agent),
        census_now=datetime.now(timezone.utc).replace(tzinfo=None),
        held=lambda: _held_by_this_session(args.goal_id, args.source),
        reducer_policy=(_load_session_doc(args.reducer_policy_file, args.agent,
                                          REDUCER_POLICY_RECORD_FILENAME)
                        if args.deviation == REDUCER_POLICY_CODE else None))

    # The code actually used: the walk branch names one the caller never passed.
    _log_gate_firing(
        decision_path, args.agent, args.goal_id,
        verdict.get("top_goal_id") if isinstance(verdict, dict) else None,
        override_event["code"] if override_event else args.deviation)

    if exit_code == 2:
        print(message, file=sys.stderr)
        return 2
    if override_event is not None:
        _log_override(override_event, args.agent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
