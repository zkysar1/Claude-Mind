#!/usr/bin/env python3
"""Release an unfinished worker unit, with the right defer shape, by script.

worker-loop Phase 4a's DID-NOT-FINISH path had the model pick a branch by rule
and hand-compose up to three writes in the same step:
  - aspirations-release.sh <goal> --source S --reason R --reason-kind K;
  - for a not-due gate, the defer: either the long-window shape
    (defer_reason "precondition_unmet: <gate>", plus the predicate stored with
    goal-precondition-set.sh, guard-4306; the text says so when the gate is
    not machine-checkable) or the short-window shape (under 2 h: predicate,
    deferred_until set to the release's own time, NO defer_reason;
    core/config/rationale/worker-defer-short-window.md);
  - for a locus release, requires_capability '["<token>"]' (KNOWN_CAPABILITIES,
    guard-7022) and intended_agent when a convention names the holder, NO defer;
  - for work bound to one machine's data or state, any kind: the predicate
    (file_check, or host_is when the remedy is the machine's own state), since a
    release alone stores no gate and re-offers the goal to every Body.
A not-due gate that names a future date bare is refused: it would auto-pair into
deferred_until and supersede the stored wake (g-115-16129).
A not-due wait whose end a clock can name (a net date, an after_time entry) is refused when it ends
at or after the expiry of the goal's own live deploy hold (g-378-19847).
A not-due gate has to say what ends the wait (g-353-13854). Nothing re-reads words, so a wait in
words alone asked nobody to end it and important goals stood behind such waits. One of these does:
  - --waits-on G2: the open goal that does the missing step, stored as goal_completed_after;
  - a moment to look again in the words ('net', 'by', 'until' or 'not before' <date>[T<time>]; a time
    alone is today's), stored as an after_time precondition instead of the free-form defer_reason
    (g-306-865). A goal handed back not-due before comes back no sooner than its net backoff allows
    (gates/net_backoff.py), and the output says when. Another wait the goal still stores holds it too:
    a not-due release moves a limit of that one that has passed by up to one step of the ladder, so the
    goal can come back that much later than the moment named here;
  - --predicate-file: a check that sees it;
  - --gate 'human_blocked: <the question, and where it was put to them>' when only a person can end
    it: written as the defer_reason as it is, before the release;
  - a hold the goal's record already carries. Words alone are refused.
A not-due gate that names a pull request and a word a world check watches is refused when no
predicate comes with it, and the refusal prints the entry to store: the words and the check
command are in world/config/release-wait-checks.yaml (g-378-19591). A command may also ask for
the goal, the clock and a net its hand-back history allows (g-353-13728).
A not-due release with a predicate that withholds the goal now (the writer's dry run
reads holds_now true) stores that predicate alone and sets deferred_until, with no
defer_reason: the selector keeps the goal out while the predicate fails and offers it on
the first walk after it passes, with no sweep in between (g-115-14563). A defer would
only delay that wake until the reducer's sweep cleared it. A release stamps its own time,
and a deferred_until older than that stamp does not end the 12 h not-due hold, so the
value is read when its step runs, after the release landed, never when the plan is made.
With no predicate, one that already passes, one the selector drops (selector_skip) or a
dry run that could not say, the long-window pair is written as before. --window short or
long forces either shape. A wait that the writer refuses (RC_REFUSED) ends the hand-back
before any write: rc 2 with its reason, and nothing to finish by hand.
A bare not-due release re-arms finished work at rank 1 (g-115-5177), and two
goals released with a hand-written short-window defer stayed hidden past their
own wait (g-374-16985, g-370-09). The kind, gate text, window and predicate
stay the model's judgement; this script makes the writes in order.

Usage:
  worker-release.py --goal G --source world|agent --reason "<why>"
      --kind progress|other
    | --kind role --role-act ACT        (the act a worker leaves to the reducer, a key of
                                         reducer_selection_policy.ROLE_RELEASE_ACTS)
    | --kind not-due --gate "<the condition>" [--window long|short]
          [--waits-on G2 | --predicate-file F]        (short requires one, or a moment in the gate)
    | --kind locus --capability TOKEN [--intended-agent A]
      [--predicate-file F] [--successor G2] [--dry-run]
--successor G2 (any kind): the goal's remainder moved to goal G2, so this goal waits until G2
completes (a goal_completed_after precondition stored before the release, g-378-19898).
Everything is checked before the first write. rc 0 all written, 1 a write
failed (the steps say which, and a defer that failed after the release names
the command to finish it), 2 bad arguments. Prints {"steps": [...], ...}.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402

TIMEOUT = 120
RELEASE_TIMEOUT = 300  # the release can park the unit's unfinished edits after its own work (release_wip.py)
KINDS = ("progress", "not-due", "locus", "role", "other")
NOT_CHECKABLE = " (not machine-checkable)"
# A hold that only a person can end: never cleared by time, surfaced to them by the precheck.
HUMAN_BLOCKED = "human_blocked:"
# The writer's refusal when the net backoff refuses the entry (). Read straight from
# the dry run's returncode; the message says what it is, so no duplicate here.
RC_NET_BACKOFF = 10
# Every answer of the writer that means no: the entry is refused, the goal's verification is no
# object, the goal holds its most waits already, the net backoff. Its other failures say nothing
# about the entry.
RC_REFUSED = (2, 4, 8, RC_NET_BACKOFF)
# Stands for the clock at the moment a step runs: plan() is called before the release is
# written, so a time read there can be older than the release's own stamp.
NOW_AT_RUN = object()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def plan(a, predicate_text=None, now=None, holds=None):
    """plan_release()'s writes, with the successor gate stored first when --successor is given.

    A goal whose remainder moved to a successor goal must not stay claimable beside it: two seats
    then work the same files (g-378-19898). The gate is a goal_completed_after precondition on the
    successor, stored BEFORE the release so the goal already carries a hold when the release's kind
    check runs (g-306-857). A successor that is already complete is refused: the original has
    nothing left to wait for, so close it or carry on."""
    steps = _plan_release(a, predicate_text, now, holds)
    succ = (getattr(a, "successor", None) or "").strip()
    if not succ:
        return steps
    if not re.fullmatch(r"g-\d+-\d+", succ):
        raise ValueError(f"--successor {succ!r} is not a goal id")
    if succ == a.goal:
        raise ValueError("--successor must be a different goal than --goal")
    if _goal_status(succ, a.source) in ("completed", "skipped", "expired", "superseded"):
        raise ValueError(f"--successor {succ} is already finished: nothing is left to wait for. "
                         "Close or continue this goal instead of gating it on a finished one.")
    entry = {"id": f"pc-{a.goal.replace('-', '')}-successor", "type": "goal_completed_after",
             "goal_id": succ, "after_ref": "iso:" + (now or _now()),
             "description": f"the successor carrying this goal's remainder ({succ}) completes first"}
    return [("successor", "goal-precondition-set.sh", ["--source", a.source, a.goal, "--entry-stdin"],
             json.dumps(entry)), *steps]


def _goal_status(goal, source):
    """The goal's status, or None when its record could not be read (the check then passes)."""
    try:
        return _load_script("goal-field-append").read_goal(goal, source).get("status")
    except (Exception, SystemExit):  # noqa: BLE001 — an unread record takes no gate
        return None


def _plan_release(a, predicate_text=None, now=None, holds=None):
    """The ordered writes as (label, script, args, stdin); ValueError on bad args.

    holds is the writer's holds_now for predicate_text, None when unknown. A not-due release
    with no --window and a predicate that holds takes the predicate-only shape."""
    known = _known_capabilities()
    if a.kind != "not-due" and (a.gate or a.window or getattr(a, "waits_on", None)):
        raise ValueError("--gate, --window and --waits-on are for --kind not-due")
    if a.kind != "locus" and (a.capability or a.intended_agent):
        raise ValueError("--capability and --intended-agent are for --kind locus")
    if not (a.reason or "").strip():
        raise ValueError("--reason must say why")
    act = (getattr(a, "role_act", None) or "").strip()
    if a.kind != "role" and act:
        raise ValueError("--role-act is for --kind role")
    if a.kind == "role" and act not in _role_acts():
        # Refused here because the daemon would record it as `other` and say so on a stderr
        # that _run keeps to itself ().
        raise ValueError(f"--kind role needs --role-act, one of {sorted(_role_acts())}; when none "
                         "fits it is no role release: use --kind other, not-due or locus")
    src = ["--source", a.source]
    force = (getattr(a, "force_defer", None) or "").strip()
    if force and predicate_text is None:
        raise ValueError("--force-defer overrides a refusal the predicate writer makes; it needs "
                         "--predicate-file (the entry the refusal is about)")
    # : a not-due release whose goal carries no hold when the release runs is retyped
    # not-due -> other by the daemon (_no_hold_release_kind, ): nothing says WHEN the
    # goal is due, so a not-due hold would only re-offer it after 12 h. The hold the plan is about
    # to write is the gate. Storing it BEFORE the release runs is what keeps the kind: at the
    # release's kind check the goal already carries a precondition, so the retype never fires. The
    # release step is still built first and inserted at index 0, so it runs first on disk and a
    # failed hold step still reports the release as done (the rest-of-steps path is unchanged).
    release = ("release", "aspirations-release.sh",
               [a.goal, *src, "--reason", a.reason.strip(), "--reason-kind", a.kind,
                *(["--role-act", act] if act else [])], None)
    hold_steps = []
    pred = ("predicate", "goal-precondition-set.sh", [*src, a.goal, "--entry-stdin"], predicate_text)
    if a.kind == "not-due":
        gate = (a.gate or "").strip()
        if not gate:
            raise ValueError("--kind not-due needs --gate (the condition to wait for, in words)")

        ends = _wait_ends(gate, predicate_text, now)
        exp = _hold_expiry(a.goal, a.source, _parse_now(now or _now())) if ends else None
        if exp is not None and max(ends) >= exp:
            raise ValueError(
                f"--kind not-due: the wait ends at {max(ends).isoformat()}, at or after the goal's blocker_ref "
                f"expires_at ({exp.isoformat()}): the release would park {a.goal} until after its hold has "
                "lapsed (g-378-19847). Renew the hold past that time or clear it first, or wait for "
                "something that ends before the expiry.")

        if gate.lower() in ("short", "long") or (gate.startswith("<") and gate.endswith(">")):
            # Two releases stored "precondition_unmet: short", which hid both goals from every
            # select until the 120 h fail-open (, ).
            raise ValueError(f"--gate {gate!r} is not a gate: name what must happen first, in words; "
                             "a --window value or an unfilled placeholder is not one")
        if predicate_text is None and gate.lower().startswith(HUMAN_BLOCKED):
            question = gate[len(HUMAN_BLOCKED):].strip()
            if not question or question.startswith("<"):
                raise ValueError("--gate 'human_blocked:' must say the question and where it was put to them")
            return [("defer_reason", "aspirations-update-goal.sh", [*src, a.goal, "defer_reason", gate], None),
                    release]
        refusal = None if predicate_text is not None else _wait_check_refusal(a.goal, gate, a.source, now)
        if refusal:
            raise ValueError(refusal)
        window = a.window or ("short" if holds and predicate_text is not None else "long")
        moment = _named_moment(gate, now) if predicate_text is None else None
        hold_steps = []
        if window == "short" and not moment:
            if predicate_text is None:
                raise ValueError("--window short needs --predicate-file, --waits-on or a moment in --gate: "
                                 "that wait is the only net")
            hold_steps += [pred, ("deferred_until", "aspirations-update-goal.sh",
                                  [*src, a.goal, "deferred_until", now or NOW_AT_RUN], None)]
        else:
            bare = None if moment else _bare_future_date(gate, now)
            if bare:
                raise ValueError(f"--gate names the future date {bare} bare: it would auto-pair into "
                                 "deferred_until and supersede the stored wake (g-115-16129); "
                                 "word it 'net <date>' or 'by <date>'")
            if _goal_has_open_turn(a.goal, now):
                # A long-window defer_reason written while the goal's OWN merge TURN is still open
                # re-creates exactly the hide the TURN is there to end: the 7th not-due release at
                # 20:23:51Z stamped "precondition_unmet: pc-g3742614-pr1491-approve" 25 s before the
                # 20:24:16Z start-by, and the TURN lapsed unstarted (handoff-watch cause=defer).
                # The bounded net is the short-window shape — deferred_until at the release time, no
                # defer_reason. .
                raise ValueError(f"{a.goal} has an open merge TURN: a long-window defer_reason written now "
                                 "re-hides the goal from every worker and the TURN lapses (g-370-12482). "
                                 "Use --window short (the bounded net: deferred_until at the release time, "
                                 "no defer_reason), or wait for the TURN to start or lapse.")
            if moment:
                # A gate that names its own moment to look again and carries no predicate: store the
                # moment as an after_time precondition instead of the free-form defer_reason, which
                # matches no sweep pattern and hid the goal past its net until the 120 h fail-open
                # (). The predicate-only shape () ends the wait at that moment: the
                # selector withholds while the predicate fails and offers the goal on the first walk
                # after it passes, unless another stored wait still holds it (see the head of this file).
                return [("predicate", "goal-precondition-set.sh", [*src, a.goal, "--entry-stdin"],
                         json.dumps(_moment_entry(a, gate, moment))), release]
            if predicate_text is None and not (getattr(a, "successor", None) or "").strip() \
                    and not _carries_an_end(a.goal, a.source, now):
                raise ValueError(_no_end_refusal(a.goal))
            text = f"precondition_unmet: {gate}" + ("" if predicate_text is not None else NOT_CHECKABLE)
            hold_steps.append(("defer_reason", "aspirations-update-goal.sh",
                               [*src, a.goal, "defer_reason", text], None))
            if predicate_text is not None:
                # : the predicate goes before the release so the goal carries a hold when
                # the release's kind check runs; a deferred_until is a clock stamp, not a gate, and
                # stays after the release.
                hold_steps = [pred, *hold_steps]
    elif a.kind == "locus":
        tok = (a.capability or "").strip()
        if tok not in known:
            raise ValueError(f"--capability must be one of {sorted(known)}")
        hold_steps.append(("requires_capability", "aspirations-update-goal.sh",
                           [*src, a.goal, "requires_capability", json.dumps([tok])], None))
        if (a.intended_agent or "").strip():
            hold_steps.append(("intended_agent", "aspirations-update-goal.sh",
                               [*src, a.goal, "intended_agent", a.intended_agent.strip()], None))
    if a.kind != "not-due" and predicate_text is not None:
        # Work bound to one machine's data or state: a release alone stores no gate,
        # so the goal is re-offered to every Body ().
        hold_steps.append(pred)
    # : for a not-due release the predicate (the structured gate) is stored BEFORE the
    # release, so the goal already carries a hold when the daemon's kind check runs and not-due
    # keeps its kind (_no_hold_release_kind, ) — and a predicate write that the writer
    # refuses stops the run before the claim is released (outcome 3). The defer fields
    # (defer_reason, deferred_until) are clocks, not gates, and stay AFTER the release:
    # deferred_until's value is read when its step runs, after the release stamped its own time.
    if a.kind == "not-due" and hold_steps and hold_steps[0][0] == "predicate":
        return [*hold_steps[:1], release, *hold_steps[1:]]
    return [release, *hold_steps]


# A pull request named by number: "PR 12", "PRs #12", "pull request 12" or "owner/name#12".
_PR_NAMED = re.compile(r"\b(?:PRs?|pull\s+requests?)\s*#?\s*(\d+)\b|\b[\w.-]+/[\w.-]+#(\d+)\b", re.I)


def _repo_named(gate, repos):
    """The one owner/name the gate means, or None when it names none or more than one.

    repos maps a word a gate may use to owner/name (the world's list). An owner/name written
    in the gate wins when its owner is one the list knows."""
    owners = {v.split("/")[0] for v in repos.values() if isinstance(v, str) and "/" in v}
    found = set()
    for owner in owners:
        found.update(re.findall(rf"(?<![\w-])({re.escape(owner)}/[\w.-]*[\w-])", gate))
    if not found:
        found = {slug for word, slug in repos.items()
                 if re.search(rf"(?<![\w-]){re.escape(str(word))}(?![\w-])", gate, re.I)}
    return found.pop() if len(found) == 1 else None


def _load_script(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPT_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _hand_backs(goal, source):
    """The goal's hand-back rows, or None when its record could not be read.

    goal-field-append.py owns the read of one whole goal record; it exits on a read it cannot
    trust."""
    try:
        return _load_script("goal-field-append").read_goal(goal, source).get("release_negatives") or []
    except (Exception, SystemExit):  # noqa: BLE001 — an unread history takes the longest net
        return None


def _record(goal, source):
    """The goal's stored record, or None when it could not be read: an unread record refuses nothing."""
    try:
        return _load_script("goal-field-append").read_goal(goal, source)
    except (Exception, SystemExit):  # noqa: BLE001 — it exits on a read it cannot trust
        return None


def _waits_on_entry(a, now=None):
    """The stored wait for --waits-on; ValueError unless it names an open goal ().

    The goal is looked up as the selector will look it up (predicate.py). Any completion of a one-time
    goal ends the wait, also one that this machine has not heard of yet; a recurring goal has to complete
    once more from now on."""
    from gates.intake_route import way_back
    from predicate import _OPEN_GOAL_STATUSES, _resolve_goal_referent
    other = a.waits_on.strip()
    if not re.fullmatch(r"g-\d+-\d+(?:-[a-z0-9]+)*", other):
        raise ValueError(f"--waits-on {other!r} is not a goal id")
    if other == a.goal:
        raise ValueError("--waits-on must name a different goal than --goal")
    record, where, status = _resolve_goal_referent(other)
    if status not in _OPEN_GOAL_STATUSES:
        raise ValueError(f"--waits-on {other}: " + {
            "completed": "it is completed, so nothing is left to wait for. Go on with this goal.",
            "candidate": "it is parked: it is offered to nobody, so nobody would end this wait. Do that step "
                         "now, or say in --gate when to look again: 'net <YYYY-MM-DD>T<HH:MM>'. "
                         + way_back(other, "agent" if where == "agent" else "world"),
            None: "no goal with that id is found here. Check the id; one that was filed on another machine a "
                  "moment ago arrives with the next pull.",
        }.get(status, f"it ended as {status} without completing, so this wait would never open. Name the goal "
                      "that does the step now."))
    since = now or _now()
    if record and record.get("created_at") and not record.get("recurring"):
        since = str(record["created_at"])[:19]
    return json.dumps({"id": f"pc-{a.goal.replace('-', '')}-waits-on", "type": "goal_completed_after",
                       "goal_id": other, "after_ref": "iso:" + since,
                       "description": f"{other} does the step this goal waits for: {(a.gate or '').strip()}"})


def _moment_entry(a, gate, moment):
    """The after_time wait for a moment the gate names, not sooner than the goal's net backoff allows.

    The writer refuses an earlier clock (gates/net_backoff.py), and the claim would then still be held.
    Moving the moment costs the agent no second call, and the output says when the goal comes back."""
    from gates.net_backoff import evaluate_net_backoff
    entry = {"id": f"pc-{a.goal.replace('-', '')}-net", "type": "after_time", "anchor": moment,
             "delay_seconds": 0, "description": f"the moment to look again named in the wait: {gate}"}
    record = _record(a.goal, a.source) or {}
    verdict = evaluate_net_backoff(entry, record.get("release_negatives"), recurring=bool(record.get("recurring")))
    if verdict["refuse"]:
        entry["anchor"] = verdict["minimum_net"]
        entry["description"] += (f" (moved from {moment}: handed back not-due {verdict['count']} time(s) "
                                 "since its last progress entry)")
    return entry


def _carries_an_end(goal, source, now=None):
    """Does the goal's record already say what ends this wait: blocked_by, fire_when, a deferred_until
    still ahead, or a stored wait that this release keeps? A pin says where, not when, and counts for
    nothing here. True when the record could not be read."""
    record = _record(goal, source)
    if record is None or record.get("blocked_by") or record.get("fire_when"):
        return True
    from gates.net_backoff import is_pin, net_times, parse_ts, waits_on_event
    from gates.stored_waits import live_entries
    at = _parse_now(now or _now())
    until = parse_ts(record.get("deferred_until"))
    return bool(until and until > at) or any(
        waits_on_event(w) or (not is_pin(w) and any(t > at for _label, t in net_times(w)))
        for w in live_entries(record.get("verification"), record.get("claimed_at")) if isinstance(w, dict))


def _no_end_refusal(goal):
    """What an agent is told whose gate names no end, in the order it should try them ()."""
    return ("--gate says what you wait for, but not what ends the wait. Nothing re-reads words, so nobody "
            "would be asked to do it and the goal would stand still (g-353-13854). In this order: "
            "(1) Can you do that step now? Do it and go on with the goal. "
            "(2) An open goal does it: add --waits-on <goal id>. "
            f"(3) No goal does it yet: file one (origin_signal \"unblock:{goal}\", so that it is not parked; "
            "guard-6734), then add --waits-on with its id. "
            "When it comes by itself, say in --gate when to look again: 'net <YYYY-MM-DD>T<HH:MM>' (a time "
            "alone is today's), or pass a check that sees it with --predicate-file. When only a person can do "
            "it: --gate 'human_blocked: <the question, and where it was put to them>'.")


def _with_claim_since(a, predicate_text):
    """A review_verdict entry with `since` read from the goal before this release ends its claim.

    gates/stored_waits.py review_since says which moment that is. The writer asks it too, but may run
    after the release, which clears claimed_at. Any other entry, one that brings its own since, and a
    goal that cannot be read are passed on as given."""
    entry = json.loads(predicate_text)
    if entry.get("type") != "review_verdict" or entry.get("since"):
        return predicate_text
    from gates.stored_waits import review_since
    since = review_since(_record(a.goal, a.source) or {}, a.goal, entry.get("goal_id") or a.goal)
    return json.dumps({**entry, "since": since}) if since else predicate_text


def _wait_check_refusal(goal, gate, source, now=None):
    """The refusal for a not-due gate that names a pull request and a word a world check
    watches while no predicate came with it, else None (g-378-19591).

    Nothing re-reads a wait in words, so such a goal stays hidden after the thing it waits for
    has happened. The words and the check command are the world's
    (world/config/release-wait-checks.yaml), so core names no domain script; with no overlay
    nothing is refused. A wrong match costs the caller one predicate, which the message says."""
    m = _PR_NAMED.search(gate)
    if not m:
        return None
    from _world_config import load_world_config
    cfg = load_world_config("release-wait-checks", default={})
    pr = m.group(1) or m.group(2)
    for check in cfg.get("pr_checks") or []:
        if not (isinstance(check, dict) and check.get("command")
                and any(re.search(rf"\b{re.escape(str(w))}", gate, re.I)
                        for w in check.get("words") or [])):
            continue
        head = (f"--gate names PR {pr} and a wait a stored check can watch, and no --predicate-file "
                "came with it. Nothing re-reads a wait in words, so the goal would stay hidden after "
                "the thing happens (g-378-19591). ")
        repos = cfg.get("repos")
        repo = _repo_named(gate, repos) if isinstance(repos, dict) else None
        if repo is None:
            return head + ("Name the repository in --gate as <owner>/<name> to get the entry to "
                           "store, or pass your own --predicate-file.")

        at = _parse_now(now or _now())
        texts = {k: str(check.get(k, "")) for k in ("command", "description")}
        parts = {"repo": repo, "pr": pr, "goal": goal, "now": at.isoformat(timespec="seconds")}
        if any("{net}" in t for t in texts.values()):  # the only part that costs a store read
            from gates.net_backoff import net_after_release
            parts["net"] = net_after_release(_hand_backs(goal, source), at).isoformat(timespec="seconds")
        for name, value in parts.items():
            texts = {k: t.replace("{" + name + "}", value) for k, t in texts.items()}
        entry = {"id": f"pc-{goal.replace('-', '')}-pr{pr}-{check.get('id', 'wait')}",
                 "type": "command_succeeds", "timeout_seconds": check.get("timeout_seconds", 90), **texts}
        if check.get("cache_ttl_minutes") is not None:
            entry["cache_ttl_minutes"] = check["cache_ttl_minutes"]
        return head + ("If you wait for something else, pass a --predicate-file that tests it. Else "
                       f"write this entry to a file and pass it with --predicate-file: {json.dumps(entry)}")
    return None


def _bare_future_date(text, now=None):
    """The first YYYY-MM-DD in text that is after today and not worded 'net <date>'
    or 'by <date>', else None."""
    today = (now or _now())[:10]
    for m in re.finditer(r"\b(20\d\d-\d\d-\d\d)", text):
        if m.group(1) > today and not re.search(r"\b(net|by)\s+$", text[:m.start()], re.I):
            return m.group(1)
    return None


# A time that a gate names without a day, after one of the words of gates/net_backoff.py's moments, and
# what tells that the gate names a day after all, in figures or in words.
_NAMED_TIME = re.compile(r"\b(?:net|by|until|not[ _-]before)[\s=:]+((?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)(?![\d:-])", re.I)
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_NAMES_A_DAY = re.compile(rf"\b20\d\d-\d\d-\d\d|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}\b|\b{_MONTH}\.?\s+\d{{1,2}}\b"
                          r"|\btomorrow\b|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", re.I)


def _named_moment(text, now=None):
    """The first moment still ahead that text names for looking again, as an ISO string, else None.

    The words are the selector's ('net', 'by', 'until' or 'not before' <date>[T<time>],
    gates/net_backoff.py), so what is stored here and what a defer in the same words means are one. A
    named moment is allowed where a bare future date is refused (_bare_future_date), because it says when
    the wait ends. A time alone is today's when the text names no day; one that passed more than twelve
    hours ago is tomorrow's ('net 01:30Z', said at 23:10Z). (g-306-865, g-353-13854)"""
    from gates.net_backoff import WORDS_WAIT_PREFIX, named_moments
    named = named_moments(f"{WORDS_WAIT_PREFIX} {text}")
    clocks = [] if _NAMES_A_DAY.search(text) else _NAMED_TIME.findall(text)
    if not named and not clocks:
        return None
    at = _parse_now(now or _now())
    for clock in clocks:
        then = datetime.combine(at.date(), datetime.strptime(clock[:5], "%H:%M").time())
        named.append(then + timedelta(days=1) if at - then > timedelta(hours=12) else then)
    ahead = [m for m in named if m > at]
    return min(ahead).isoformat() if ahead else None


def _known_capabilities():
    from _runner_capabilities import KNOWN_CAPABILITIES
    return KNOWN_CAPABILITIES


def _role_acts():
    from reducer_selection_policy import ROLE_RELEASE_ACTS
    return ROLE_RELEASE_ACTS


def _parse_now(now):
    """The plan's `now` argument (an ISO string or None) as a naive-UTC datetime for
    the open-TURN check; None when absent so the SSOT falls back to its own clock."""
    if not now:
        return None
    if isinstance(now, datetime):
        return now.replace(tzinfo=None)
    return datetime.fromisoformat(str(now)).replace(tzinfo=None)


def _wait_ends(gate, predicate_text, now=None):
    """The moments a clock can name for the end of this wait: the one the gate's words name, and
    anchor plus delay of an after_time entry. [] when there is none."""
    ends = [parse_naive_iso(_named_moment(gate, now))]
    entry = json.loads(predicate_text) if predicate_text is not None else {}
    if entry.get("type") == "after_time":
        try:
            ends.append(parse_naive_iso(entry["anchor"]) + timedelta(seconds=entry["delay_seconds"]))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass  # no moment to compare; the writer refuses an entry its evaluator cannot read
    return [e for e in ends if e is not None]


def _hold_expiry(goal_id, source, now):
    """When the goal's own deploy hold ends, or None when it carries no live one: is_live_lease, since
    every other blocker_ref gets an expiry too and a lapsed one has nothing left to lose. Fails open
    (None) when the record cannot be read."""
    from gates.blocker_ref import is_live_lease
    try:
        ref = _load_script("goal-field-append").read_goal(goal_id, source).get("blocker_ref")
    except (Exception, SystemExit):  # noqa: BLE001 — an unread record takes no gate
        return None
    return parse_naive_iso(ref["expires_at"]) if is_live_lease(ref, now=now) else None


def _goal_has_open_turn(goal, now=None):
    """True iff `goal` has an OPEN, unstarted merge TURN on the coordination board (the
    turn_open SSOT). FAILS OPEN (False on any fault) so a board fault never blocks a
    release. World dir resolves as MIND_WORLD > _paths.WORLD_DIR, matching the selector's
    BOARD_COORD_PATH (goal-selector.py). g-370-12482."""
    try:
        from _paths import WORLD_DIR as _WORLD_DIR
        import os
        world = os.environ.get("MIND_WORLD") or _WORLD_DIR
        if not world:
            return False
        from turn_open import goal_has_open_turn
        return goal_has_open_turn(goal, world, _parse_now(now))
    except Exception:  # noqa: BLE001 — fail open: an unreadable board never blocks a release
        return False


def _run(script, args, stdin=None):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True,
                          timeout=RELEASE_TIMEOUT if script == "aspirations-release.sh" else TIMEOUT)


def _refusal(rc, said):
    """What the agent is told when the writer said no (RC_REFUSED): why, and that nothing was written."""
    if rc == RC_NET_BACKOFF:
        return (f"the net backoff refuses this predicate entry and the release was not written: {said}. "
                "Pass the predicate file with --override-net-backoff appended, or re-run after the backoff "
                "window closes. No defer_reason was written.")
    return ("the wait was refused, so nothing was written and this session still holds the goal. Mend the "
            f"wait, or name another end, and hand the goal back again. The writer said: {said}")


def holds_now(a, predicate_text, run=None):
    """(holds, refusal): holds True/False/None as the dry run's verdict (None when it could not
    say); refusal is the message for the agent when the writer said no (RC_REFUSED), else None.
    A refusal is distinct from an unparseable dry run: the writer said no, not that it could
    not say, and the caller must not write a defer for a refused predicate.
    Nothing is written: goal-precondition-set.sh --dry-run stops before its write."""
    run = run or _run
    force = (getattr(a, "force_defer", None) or "").strip()  # it lifts a refusal, so the dry run has to know it
    try:
        p = run("goal-precondition-set.sh",
                ["--source", a.source, a.goal, "--entry-stdin", "--dry-run",
                 *(["--force-defer", force] if force else [])], predicate_text)
        if p.returncode in RC_REFUSED:
            return None, _refusal(p.returncode, (p.stderr or p.stdout or "").strip())
        if p.returncode != 0:
            return None, None
        verdict = json.loads(p.stdout).get("holds_now")
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return None, None
    return (verdict if isinstance(verdict, bool) else None), None


def pred_with_force(step, force):
    """The predicate step carrying --force-defer, so a wait on the goal's OWN pull request
    (the writer's own-PR refusal, g-370-12187) can be stored when the merge is landed by a
    named seat, not by a Body of this goal."""
    if not force:
        return step
    label, script, args, stdin = step
    return (label, script, [*args, "--force-defer", force], stdin)


def _comes_back(steps):
    """What the agent is told about a wait for a moment: when the goal comes back, and that it was moved."""
    entry = next((json.loads(st) for label, _s, _a, st in steps if label == "predicate" and st), {})
    if entry.get("type") != "after_time":
        return {}
    moved = re.search(r" \((moved from .*)\)$", entry["description"], re.S)
    return {"comes_back_at": entry["anchor"], **({"note": moved.group(1) + ". When that moment is a real event, "
            "store it with goal-precondition-set.sh --override-net-backoff \"<why>\"."} if moved else {})}


def _at_run(args):
    return [_now() if x is NOW_AT_RUN else x for x in args]


def _cmd_text(script, args, stdin):
    shown = " ".join(json.dumps(x) if (" " in x or not x) else x for x in _at_run(args))
    return f"bash core/scripts/{script} {shown}" + (" < <entry>" if stdin else "")


def execute(steps, run=None):
    run = run or _run
    done = []
    for i, (label, script, args, stdin) in enumerate(steps):
        try:
            p = run(script, _at_run(args), stdin)
            rc, err = p.returncode, (p.stderr or p.stdout or "").strip()[-1500:]  # a refusal whole
        except (OSError, subprocess.TimeoutExpired) as e:
            rc, err = None, str(e)[:300]
        done.append({"step": label, "ok": rc == 0, "rc": rc, **({} if rc == 0 else {"error": err})})
        if rc != 0:
            rest = [_cmd_text(s, a, st) for _l, s, a, st in steps[i:]]
            return done, rest
    return done, []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", required=True, choices=["world", "agent"])
    ap.add_argument("--reason", required=True)
    ap.add_argument("--kind", required=True, choices=KINDS)
    ap.add_argument("--role-act")
    ap.add_argument("--gate")
    ap.add_argument("--window", choices=["long", "short"])
    ap.add_argument("--predicate-file")
    ap.add_argument("--waits-on", metavar="GOAL", help="not-due: the open goal that does the step this goal "
                    "waits for; this goal is offered again when that one completes (g-353-13854)")
    ap.add_argument("--capability")
    ap.add_argument("--intended-agent")
    ap.add_argument("--successor", help="goal id of the successor carrying this goal's remainder; "
                    "this goal then waits until it completes (g-378-19898)")
    ap.add_argument("--force-defer", metavar="WHO_AND_WHY",
                    help="pass through to the predicate writer: one line saying who lands the "
                         "pull request and why no Body of this goal has to run the merge")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        pred = None
        if a.waits_on:
            if a.predicate_file:
                raise ValueError("--waits-on stores a wait of its own: pass it or --predicate-file, not both")
            pred = _waits_on_entry(a)
        if a.predicate_file:
            pred = Path(a.predicate_file).read_text(encoding="utf-8")
            if not isinstance(json.loads(pred), dict):
                raise ValueError("--predicate-file must hold one JSON object (the precondition entry)")
        steps = plan(a, pred, holds=True)  # refuse bad arguments before anything runs
        if pred is not None:
            pred = _with_claim_since(a, pred)
            steps = plan(a, pred, holds=True)
        holds = None
        if pred is not None and a.window is None:
            holds, refusal = holds_now(a, pred)
            if refusal:
                # The writer refuses the predicate entry now (: the net backoff). Writing
                # the long-window defer_reason first would hide the goal behind free text the
                # predicate step then fails to replace (rc 10), leaving a stale defer with no
                # predicate, and a release first (every other kind) would offer the goal without its
                # wait. Refuse before the release so the caller can retry with a predicate that
                # carries --override-net-backoff, wait out the backoff, or mend the entry.
                print(json.dumps({"error": refusal}))
                return 2
            steps = plan(a, pred, holds=holds)
        # : --force-defer rides the predicate step, so it is applied after the shape is
        # chosen (plan() refuses it without a predicate) and before anything runs.
        force = (a.force_defer or "").strip()
        if force:
            steps = [pred_with_force(s, force) if s[0] == "predicate" else s for s in steps]
    except (OSError, ValueError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    back = {} if pred is not None else _comes_back(steps)
    if a.dry_run:
        print(json.dumps({"dry_run": True, "steps": [_cmd_text(s, ar, st) for _l, s, ar, st in steps],
                          **({} if holds is None else {"holds_now": holds}), **back}))
        return 0
    done, rest = execute(steps)
    if done[0]["step"] in ("predicate", "successor") and done[0]["rc"] in RC_REFUSED:
        # Refused at the first write (a forced window or a moment asks no dry run): nothing was
        # written, and the commands that are left would hand the goal back without its wait.
        print(json.dumps({"error": _refusal(done[0]["rc"], done[0]["error"])}))
        return 2
    out = {"goal": a.goal, "kind": a.kind, "steps": done, **back}
    if holds is not None:
        out["holds_now"] = holds
    if rest:
        out["not_done"] = rest
        if not any(d["step"] == "release" and d["ok"] for d in done):
            out["warning"] = ("NOT released: treat the goal as still claimed by this session. "
                              "Run the not_done commands.")
        else:
            out["warning"] = ("released, but the defer is incomplete: a not-due release with no defer "
                              "re-arms at rank 1 (g-115-5177). Run the not_done commands.")
    print(json.dumps(out))
    return 1 if rest else 0


if __name__ == "__main__":
    sys.exit(main())
