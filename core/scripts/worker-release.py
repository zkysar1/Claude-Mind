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
long forces either shape.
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
          [--predicate-file F]        (short requires it)
    | --kind locus --capability TOKEN [--intended-agent A]
      [--predicate-file F] [--dry-run]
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
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 120
KINDS = ("progress", "not-due", "locus", "role", "other")
NOT_CHECKABLE = " (not machine-checkable)"
# Stands for the clock at the moment a step runs: plan() is called before the release is
# written, so a time read there can be older than the release's own stamp.
NOW_AT_RUN = object()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def plan(a, predicate_text=None, now=None, holds=None):
    """The ordered writes as (label, script, args, stdin); ValueError on bad args.

    holds is the writer's holds_now for predicate_text, None when unknown. A not-due release
    with no --window and a predicate that holds takes the predicate-only shape."""
    known = _known_capabilities()
    if a.kind != "not-due" and (a.gate or a.window):
        raise ValueError("--gate and --window are for --kind not-due")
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
    steps = [("release", "aspirations-release.sh",
              [a.goal, *src, "--reason", a.reason.strip(), "--reason-kind", a.kind,
               *(["--role-act", act] if act else [])], None)]
    pred = ("predicate", "goal-precondition-set.sh", [*src, a.goal, "--entry-stdin"], predicate_text)
    if a.kind == "not-due":
        gate = (a.gate or "").strip()
        if not gate:
            raise ValueError("--kind not-due needs --gate (the condition to wait for, in words)")
        if gate.lower() in ("short", "long") or (gate.startswith("<") and gate.endswith(">")):
            # Two releases stored "precondition_unmet: short", which hid both goals from every
            # select until the 120 h fail-open (, ).
            raise ValueError(f"--gate {gate!r} is not a gate: name what must happen first, in words; "
                             "a --window value or an unfilled placeholder is not one")
        refusal = None if predicate_text is not None else _wait_check_refusal(a.goal, gate, a.source, now)
        if refusal:
            raise ValueError(refusal)
        window = a.window or ("short" if holds and predicate_text is not None else "long")
        if window == "short":
            if predicate_text is None:
                raise ValueError("--window short needs --predicate-file: the predicate is the only net")
            steps += [pred, ("deferred_until", "aspirations-update-goal.sh",
                             [*src, a.goal, "deferred_until", now or NOW_AT_RUN], None)]
        else:
            bare = _bare_future_date(gate, now)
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
            text = f"precondition_unmet: {gate}" + ("" if predicate_text is not None else NOT_CHECKABLE)
            steps.append(("defer_reason", "aspirations-update-goal.sh",
                          [*src, a.goal, "defer_reason", text], None))
            if predicate_text is not None:
                steps.append(pred)
    elif a.kind == "locus":
        tok = (a.capability or "").strip()
        if tok not in known:
            raise ValueError(f"--capability must be one of {sorted(known)}")
        steps.append(("requires_capability", "aspirations-update-goal.sh",
                      [*src, a.goal, "requires_capability", json.dumps([tok])], None))
        if (a.intended_agent or "").strip():
            steps.append(("intended_agent", "aspirations-update-goal.sh",
                          [*src, a.goal, "intended_agent", a.intended_agent.strip()], None))
    if a.kind != "not-due" and predicate_text is not None:
        # Work bound to one machine's data or state: a release alone stores no gate,
        # so the goal is re-offered to every Body ().
        steps.append(pred)
    return steps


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


def _with_claim_since(a, predicate_text):
    """A review_verdict entry with `since` read from the claim this release is about to end.

    The writer fills it from the claim too, but it runs after the release, which clears
    claimed_at: it would fall back to its own clock, and a verdict written between the claim
    and that write would never open the wait. Any other entry, one that brings its own since,
    and a goal that cannot be read are passed on as given."""
    entry = json.loads(predicate_text)
    if entry.get("type") != "review_verdict" or entry.get("since"):
        return predicate_text
    try:
        claimed_at = _load_script("goal-field-append").read_goal(a.goal, a.source).get("claimed_at")
    except (Exception, SystemExit):  # noqa: BLE001 — the writer reads the goal again and decides
        return predicate_text
    return json.dumps({**entry, "since": claimed_at}) if claimed_at else predicate_text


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
                          capture_output=True, text=True, timeout=TIMEOUT)


def holds_now(a, predicate_text, run=None):
    """True when the writer's dry run says the predicate withholds the goal now, False when it
    says it does not (it passes, or the selector drops it), None when the dry run could not say.
    Nothing is written: goal-precondition-set.sh --dry-run stops before its write."""
    run = run or _run
    try:
        p = run("goal-precondition-set.sh",
                ["--source", a.source, a.goal, "--entry-stdin", "--dry-run"], predicate_text)
        if p.returncode != 0:
            return None
        verdict = json.loads(p.stdout).get("holds_now")
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return None
    return verdict if isinstance(verdict, bool) else None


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
            rc, err = p.returncode, (p.stderr or p.stdout or "").strip()[-300:]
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
    ap.add_argument("--capability")
    ap.add_argument("--intended-agent")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        pred = None
        if a.predicate_file:
            pred = Path(a.predicate_file).read_text(encoding="utf-8")
            if not isinstance(json.loads(pred), dict):
                raise ValueError("--predicate-file must hold one JSON object (the precondition entry)")
        steps = plan(a, pred, holds=True)  # refuse bad arguments before anything runs
        if pred is not None:
            pred = _with_claim_since(a, pred)
            steps = plan(a, pred, holds=True)
        holds = None
        if a.kind == "not-due" and pred is not None and a.window is None:
            holds = holds_now(a, pred)
            steps = plan(a, pred, holds=holds)
    except (OSError, ValueError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    if a.dry_run:
        print(json.dumps({"dry_run": True, "steps": [_cmd_text(s, ar, st) for _l, s, ar, st in steps],
                          **({} if holds is None else {"holds_now": holds})}))
        return 0
    done, rest = execute(steps)
    out = {"goal": a.goal, "kind": a.kind, "steps": done}
    if holds is not None:
        out["holds_now"] = holds
    if rest:
        out["not_done"] = rest
        if done[0]["ok"]:
            out["warning"] = ("released, but the defer is incomplete: a not-due release with no defer "
                              "re-arms at rank 1 (g-115-5177). Run the not_done commands.")
    print(json.dumps(out))
    return 1 if rest else 0


if __name__ == "__main__":
    sys.exit(main())
