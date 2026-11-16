"""Decide what /start does with a runner-claim acquire exit code.

WHY THIS EXISTS (2026-09-10, from a live paying-member incident).

A member's Vinheim resident agent ran for a billed hour and did nothing. Its own
end-of-run mail said: *"Attempted runner-claim acquire and it failed because the
daemon was unreachable (ACQUIRE_RC=1). Agent remains IDLE."* It then spent the
hour re-reading its context and mailing the owner the same three options twice,
tripping a burn-rate alarm at 21x baseline and billing $1.96 for a stopped agent.

THE AGENT WAS NOT WRONG TO BE CONFUSED — the instructions had a hole.

  * `runner-claim.sh` header, rc contract: "1 — daemon returned an error
    (caller decides; the three mutating call sites fail open)."
  * `core/config/start-phase-c.md` (the UNINITIALIZED flow): "HALT ON
    ACQUIRE_RC=4 ... Any OTHER non-zero rc is FAIL-OPEN: log and PROCEED."
  * `.claude/skills/start/SKILL.md` (the IDLE->autonomous flow — the path a
    resident actually takes): documents `ACQUIRE_RC=4 + reducer_only` and
    `ACQUIRE_RC=4 otherwise`, and **says nothing at all about any other
    non-zero rc**.

So the rule covering the COMMON transient failure lived only in a different file
describing a different flow. An LLM executing the primary path saw a failed
acquire, found no sanctioned branch, and stopped — reading the surrounding bold
HALT/refusal language as the closest match. The rare dangerous branch (rc=4) was
emphasised AND pinned by a test; the common benign branch was neither.

That is rb-189's class (declared-but-unenforced capability: skill docs are not
workflow enforcement) with guard-399's remedy (write the bash path before an
"LLM must do X at step N" instruction is worth anything). This module is that
path: the caller runs it instead of interpreting an integer against prose.

POLICY IS INHERITED, NOT INVENTED. rc=4 is the only refusal, exactly as
start-phase-c.md already states; every other non-zero rc fails open EXCEPT
rc=2, which halts (below).

RC=2 HALTS (2026-10-27, the decision this docstring once deferred). rc=2 is bad
usage — no runner token, no agent, a bad argument — so the acquire never asked
the backend and nothing is known about the claim. A worker Body on a fleet box ran the
acquire BEFORE /start's runner-token triple-write, got rc=2, read `proceed`, and
set RUNNING as a second reducer beside the live claim holder; within 20 minutes
it had run the reducer-only stranded-claim sweep with --apply. Failing open is
right for rc=1, a transient daemon fault (the incident above). It is wrong for
rc=2: the fault is a step this caller skipped, re-running it fixes it, and the
open direction runs a reducer with no claim. The HALT reason tells the caller
exactly what to re-run, so a halt is never a dead end (the 2026-09-10 lesson).

`decide()` is pure: no filesystem, environment, clock or subprocess, so every
branch is reachable from a test without a daemon or a second machine
(guard-1165).
"""

import sys

# Verdicts. The caller switches on these; they are the whole API surface.
PROCEED = "proceed"
JOIN_AS_WORKER = "join-as-worker"
REFUSE = "refuse"
HALT = "halt"

#: The ONLY exit code that refuses the autonomous start. Everything else
#: fails open, except USAGE_RC. See the module docstring — this mirrors
#: start-phase-c.md rather than establishing new policy.
REFUSE_RC = 4

#: Bad usage: the acquire never reached the backend. Halts (module docstring).
USAGE_RC = 2


def decide(rc, reducer_only=False):
    """Map a `runner-claim.sh acquire` exit code to a /start verdict.

    Returns ``(verdict, reason)``. ``verdict`` is always one of
    :data:`PROCEED`, :data:`JOIN_AS_WORKER`, :data:`REFUSE` or :data:`HALT`, so
    the caller never has to handle an unmapped integer — which is precisely the
    gap that stranded a paying member's agent.

    ``reducer_only`` is the `/start --reducer-only` flag: it converts the
    peer-holds case from an automatic worker-join into a refusal.
    """
    try:
        rc = int(rc)
    except (TypeError, ValueError):
        # An unreadable rc is not evidence that a peer holds the claim, and
        # refusing on it would strand the agent for the same reason this
        # module exists. Fail open and say why.
        return PROCEED, f"unreadable acquire rc {rc!r} — failing open"

    if rc == 0:
        return PROCEED, "claim acquired (or backend no-op)"

    if rc == REFUSE_RC:
        if reducer_only:
            return REFUSE, "a peer holds a live claim and --reducer-only was passed"
        return JOIN_AS_WORKER, "a peer holds a live claim — joining as a second body"

    if rc == USAGE_RC:
        return HALT, (
            "acquire rc=2 never reached the backend, so this box holds NO claim; "
            "do NOT set RUNNING or run any reducer step. If runner-claim.sh said "
            "'no runner token', the runner-token triple-write was skipped or ran "
            "after the acquire: run it now, then re-run the acquire and this "
            "verdict ONCE. Any other cause, or a second halt: stop /start and "
            "report this line")

    # Every other non-zero rc. rc=1 is the measured case: the daemon returned
    # an error / was unreachable. Failing open here is what keeps a transient
    # daemon fault from silently converting into an hour of paid idleness.
    return PROCEED, f"acquire rc={rc} is not a refusal — failing open and proceeding"


def refine_fail_open(verdict, reason, rc, holder_lookup, reducer_only=False):
    """Second look at a fail-open PROCEED ().

    decide() proceeds on every rc it cannot read as a refusal. That is right
    for a transient daemon fault on the box that should run the reducer (the
    incident above) and wrong on a box whose reducer is LIVE elsewhere: a
    worker box that hits rc=1 takes the reducer path beside the live holder,
    and only the self-fence stops it, after reducer-only steps have run there.

    ``holder_lookup()`` is asked only on that path (the acquire did not
    succeed and the verdict is PROCEED). It is
    ``reducer_self_fence.live_holder_elsewhere``: the machine id of a LIVE
    claim held by a machine that is NOT this one, else None. Only that
    positive evidence changes the verdict. None (no live claim, this box holds
    it, a daemon that cannot answer, another backend) keeps the fail-open
    PROCEED, so the paid-idleness fix above is untouched.
    """
    if verdict != PROCEED:
        return verdict, reason
    try:
        if int(rc) == 0:
            return verdict, reason
    except (TypeError, ValueError):
        pass  # an unreadable rc is not a successful acquire
    holder = holder_lookup()
    if not holder:
        return verdict, reason
    seen = (f"acquire rc={rc} did not succeed, and runner-claim status reads a LIVE "
            f"claim held by '{holder}', not this machine")
    if reducer_only:
        return REFUSE, f"{seen}, and --reducer-only was passed"
    return JOIN_AS_WORKER, f"{seen}: joining as a second body, not running beside it"


def _live_holder_elsewhere():
    """refine_fail_open's lookup: one read-only runner-claim status call."""
    import os
    agent = (os.environ.get("MIND_AGENT") or "").strip()
    if not agent:
        print("[runner-claim-acquire] note: MIND_AGENT is unset, so no live-holder "
              "check ran and the fail-open verdict stands", file=sys.stderr)
        return None
    try:
        from pathlib import Path
        from reducer_self_fence import live_holder_elsewhere
        here = Path(__file__).resolve().parent
        return live_holder_elsewhere(agent, str(here), here.parents[1] / ".env.local")
    except Exception as exc:  # the verdict must never die on its second look
        print(f"[runner-claim-acquire] note: the live-holder check failed ({exc}); "
              "the fail-open verdict stands", file=sys.stderr)
        return None


def main(argv=None, holder_lookup=None):
    """Print the verdict on stdout and the reason on stderr; exit 0 always.

    Exit status deliberately carries NO signal: the verdict is the product,
    and an exit code here would be a second thing to interpret — which is the
    failure mode this module removes. A caller that ignores stderr still gets
    a correct verdict on stdout.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    reducer_only = "--reducer-only" in argv
    positional = [a for a in argv if not a.startswith("--")]
    rc = positional[0] if positional else None

    verdict, reason = decide(rc, reducer_only=reducer_only)
    verdict, reason = refine_fail_open(verdict, reason, rc,
                                       holder_lookup or _live_holder_elsewhere,
                                       reducer_only=reducer_only)
    print(verdict)
    print(f"[runner-claim-acquire] {verdict}: {reason}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
