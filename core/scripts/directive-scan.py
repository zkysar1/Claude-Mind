#!/usr/bin/env python3
"""directive-scan -- the directive half of aspirations-select Phase 2.07, run as a script.

    bash core/scripts/directive-scan.sh ack
    bash core/scripts/directive-scan.sh honor
    bash core/scripts/directive-scan.sh ack --honor
    bash core/scripts/directive-scan.sh ack --honor --triage

WHY A SCRIPT (research item 16, run 26 and run 88). Before this, three skill sites typed
the same loop: aspirations-select's all_blocked branch, its Phase 2.07, and aspirations-all-blocked's
Step B0. Each read the directives this agent had not answered, looked up every target goal's status
to find the moot ones, marked those HANDLED, and acked the rest one call at a time. Phase 2.07 then
built the honor set by applying the addressee rules in prose, rules goal-selector.py already holds
as code. A step the model must remember to load survives compaction badly (iteration-open.py's
notes: Skill(aspirations-select) loaded on 12% of post-compaction passes), and a loop the model
copies is one it can copy wrong. directive-receipt-by-script.md made the receipt a script for the
same two reasons; this moves the loop around it.

ack. The ACK read, unchanged: `board-read.sh --channel coordination --type directive --since 24h
--unhandled-only --mark-read --json` (24h, not 96h: widening it re-acks old directives, the 5x spam
g-115-2990 fixed; --unhandled-only, not --unread-only, g-115-5921). For each directive it returns:
  * MOOT when it has target: tags and every target goal is already terminal (completed, skipped,
    expired): no reply, the HANDLED receipt only (g-115-2990), so the dedup read does not return it.
    A target whose status cannot be read is not terminal, so the directive is acked: a skipped
    receipt on live work is the worse error.
  * otherwise board-ack-directive.py's run(): the receipt, or a decline when it is addressed to
    someone else (g-370-12239). Its decision is not re-derived here.
stdout: one line per directive, "<id> <outcome>: <text, first line, cut at 300 chars>", then
"acked N, moot N, declined N, failed N". Exit 0; 2 when a board write failed (that directive stays
unhandled and the next pass tries it again); 1 on usage or no agent bound.

honor. The HONOR read, unchanged: `board-read.sh --channel coordination --type directive --since 96h
--json` (96h because a directive declares its own expires: up to about 72h, g-115-10429). Each row
goes through goal-selector.py's parse_directive_admission (expiry, weight, targets) and
directive_directed_at (who it binds: g-115-2870, g-115-4188, g-115-8827), the two functions the
selector's own DIRECTIVE-HONOR banner calls, so the banner and this set cannot disagree. Acked or
not, every admitted directive directed at this agent puts each of its target: goals in the set.
One change from the old prose: a directive with a negative weight (a deprioritisation) is left out,
as the banner already leaves it out (compels_selection), since a must-select for it would
contradict its author.
stdout: one JSON object {"directive_targeted_goals": {goal-id: directive-id}, "directives":
[{id, author, targets}]}. Exit 0; 2 when the board could not be read (the JSON then carries
"error" and an empty set: say so, do not read it as "no directives").

ack --honor. Phase 2.07 ran ack and then honor as two calls on every selection; this runs both in one
process (research item 401). The two reads stay separate, with their own windows and flags. honor
runs FIRST: the halves share one call's time and output limits, ack makes several sub-calls per
directive, and the honor read takes no receipt filter, so it never needed ack's receipts. stdout is one
line "HONOR: <the honor JSON>", then ack's lines exactly as ack prints them. Each half fails as its own
subcommand does: a failed ACK read prints its stderr line and the honor half still runs; a failed
HONOR read prints the honor error object on the HONOR line; an exception in one half prints its
traceback on stderr and the other half still runs. Exit: the worst of the two halves (2 if either
read or a board write failed).

ack --honor --triage. Phase 2.07's next fixed call was `board-triage.sh scan --begin-iteration --json`;
this runs it third, through the same _run helper (research item 484), so it still follows the
ack. It runs only when both halves exited 0: --begin-iteration refills the DO_NOW budget, and a
non-zero exit is what invites a re-run, so a re-run never finds a scan already done. Its stderr goes
to stderr; its stdout, when it exits 0 and is a JSON list, follows "TRIAGE: " verbatim. Otherwise
(skipped after a failed half, a scan exit != 0, a timeout, output that is not a JSON list, an
exception) the last line is "triage: not run (<reason>)", never an empty list, and the skill runs
the old call once. The scan never changes the exit code, which stays the two halves'. Without
--triage nothing changes.
"""
import importlib.util
import json
import os
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _paths import ENVIRONMENT_ID  # noqa: E402

CHANNEL = "coordination"
ACK_WINDOW = "24h"     # the dedup read's window ()
HONOR_WINDOW = "96h"   # must exceed the longest expires: in use ()
TERMINAL = ("completed", "skipped", "expired")   # the moot test's set, as Phase 2.07 stated it
USAGE = "usage: directive-scan.sh ack [--honor [--triage]] | honor"
TRIAGE_ARGS = ("scan", "--begin-iteration", "--json")   # Phase 2.07's board-triage call, as the skill had it
TRIAGE_TIMEOUT = 120


def _load(alias, filename):
    spec = importlib.util.spec_from_file_location(alias, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_ACK = None
_GS = None


def ack_module():
    global _ACK
    if _ACK is None:
        _ACK = _load("board_ack_directive", "board-ack-directive.py")
    return _ACK


def selector_module():
    global _GS
    if _GS is None:
        _GS = _load("goal_selector_for_directive_scan", "goal-selector.py")
    return _GS


def read_directives(window, ack_read=False):
    """The board-read rows, or None when the read failed (never an empty list for a failure)."""
    argv = [str(SCRIPT_DIR / "board-read.sh"), "--channel", CHANNEL, "--type", "directive",
            "--since", window]
    if ack_read:
        argv += ["--unhandled-only", "--mark-read"]
    argv.append("--json")
    bad = ack_module()
    try:
        proc = bad._run(argv)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return [r for r in bad._json_rows(proc.stdout) if r.get("id")]


def targets_of(directive):
    tags = ack_module()._tag_list(directive.get("tags"))
    return [t.split(":", 1)[1] for t in tags if t.startswith("target:") and t.split(":", 1)[1]]


def goal_status(goal_id):
    """The goal's status, or None when it cannot be read."""
    bad = ack_module()
    try:
        proc = bad._run([str(SCRIPT_DIR / "aspirations-query.sh"), "--goal-field", "id", goal_id, "--full"])
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    statuses = {str(r.get("status")) for r in bad._json_rows(proc.stdout)
                if (r.get("id") or r.get("goal_id")) == goal_id and r.get("status")}
    if len(statuses) != 1:
        return None   # absent, or two records that disagree: not a verified terminal state
    return statuses.pop()


def is_moot(directive, status_of=goal_status):
    targets = targets_of(directive)
    return bool(targets) and all(status_of(t) in TERMINAL for t in targets)


def _first_line(text, limit=300):
    line = str(text or "").strip().splitlines()[0] if str(text or "").strip() else ""
    return line if len(line) <= limit else line[:limit] + "..."


def run_ack(agent, self_env, rows, status_of=goal_status, ack=None, mark_handled=None):
    """(exit code, stdout lines) for the rows the ACK read returned."""
    bad = ack_module()
    ack = ack or (lambda did: bad.run(did, agent, self_env))
    mark_handled = mark_handled or bad.mark_handled
    counts = {"acked": 0, "moot": 0, "declined": 0, "failed": 0}
    lines = []
    for d in rows:
        did = d["id"]
        head = "%s (from %s)" % (_first_line(d.get("text")), d.get("author", "?"))
        if is_moot(d, status_of):
            try:
                mark_handled(did)
            except bad.BoardWriteError as exc:
                counts["failed"] += 1
                lines.append("%s failed (moot, HANDLED mark): %s -- %s" % (did, exc, head))
                continue
            counts["moot"] += 1
            lines.append("%s moot (targets %s terminal), marked HANDLED, no reply -- %s"
                         % (did, ",".join(targets_of(d)), head))
            continue
        code, line = ack(did)
        if code:
            counts["failed"] += 1
        elif line.startswith("ack-declined"):
            counts["declined"] += 1
        else:
            counts["acked"] += 1
        lines.append("%s %s -- %s" % (did, line, head))
    lines.append("acked %(acked)d, moot %(moot)d, declined %(declined)d, failed %(failed)d" % counts)
    return (2 if counts["failed"] else 0), lines


def honor_set(rows, agent, self_env, known_agents, now=None, gs=None):
    """{goal-id: directive-id} and the directives behind it, from the HONOR read's rows."""
    gs = gs or selector_module()
    now = now or datetime.now()
    targeted, directives = {}, []
    for row in rows:
        d = gs.parse_directive_admission(row, now)
        if d is None or not d["compels_selection"]:
            continue
        if not gs.directive_directed_at(d, agent, known_agents, self_env):
            continue
        directives.append({"id": d["id"], "author": row.get("author"), "targets": d["target_goals"]})
        for gid in d["target_goals"]:
            targeted.setdefault(gid, d["id"])
    return {"directive_targeted_goals": targeted, "directives": directives}


def _known_agents():
    try:
        from _agents import get_active_agents
        return set(get_active_agents())
    except Exception:   # fail-open, as the selector's banner does
        return set()


def ack_half(agent):
    """The ack subcommand: (exit code); its lines on stdout, a failed read on stderr."""
    rows = read_directives(ACK_WINDOW, ack_read=True)
    if rows is None:
        print("directive ACK read failed: nothing acked; the next pass reads again", file=sys.stderr)
        return 2
    code, lines = run_ack(agent, ENVIRONMENT_ID, rows)
    print("\n".join(lines))
    return code


def honor_half(agent, prefix=""):
    """The honor subcommand: (exit code); one JSON line on stdout, after prefix."""
    rows = read_directives(HONOR_WINDOW)
    if rows is None:
        print(prefix + json.dumps({"directive_targeted_goals": {}, "directives": [],
                                   "error": "directive HONOR read failed: the set is unknown, not empty"}))
        return 2
    print(prefix + json.dumps(honor_set(rows, agent, ENVIRONMENT_ID, _known_agents())))
    return 0


def _guarded(half, *args, **kw):
    """One half of ack --honor: an exception is that half's failure (traceback on stderr, code 1, as
    an uncaught exception exits on its own), never the end of the other half."""
    try:
        return half(*args, **kw)
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        sys.stdout.flush()


def triage_step(code):
    """--triage: the board-triage scan after an exit-0 ack --honor; "TRIAGE: <its stdout>" or one
    "triage: not run (<reason>)" line. Returns nothing: the scan never sets the exit code."""
    reason = None
    try:
        if code != 0:
            reason = "directive exit %d: the scan runs only after an exit-0 call" % code
        else:
            proc = ack_module()._run([str(SCRIPT_DIR / "board-triage.sh")] + list(TRIAGE_ARGS),
                                     timeout=TRIAGE_TIMEOUT)
            if proc.stderr:
                sys.stderr.write(proc.stderr)
            if proc.returncode != 0:
                reason = "scan exit %d" % proc.returncode
            else:
                try:
                    posts = json.loads(proc.stdout)
                except ValueError:
                    posts = None
                if not isinstance(posts, list) or not all(isinstance(p, dict) for p in posts):
                    reason = "scan output is not a JSON list of posts"
    except subprocess.TimeoutExpired:
        reason = "scan timed out after %ds" % TRIAGE_TIMEOUT
    except Exception as exc:
        traceback.print_exc()
        reason = "%s: %s" % (type(exc).__name__, exc)
    print("triage: not run (%s)" % reason if reason else "TRIAGE: " + proc.stdout.strip())
    sys.stdout.flush()


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(USAGE)
        return 0
    agent = os.environ.get("MIND_AGENT", "").strip()
    if args not in (["ack"], ["honor"], ["ack", "--honor"], ["ack", "--honor", "--triage"]) or not agent:
        print(USAGE + ("" if agent else "  (MIND_AGENT is unset: no agent bound)"), file=sys.stderr)
        return 1
    if args == ["ack"]:
        return ack_half(agent)
    if args == ["honor"]:
        return honor_half(agent)
    code = max(_guarded(honor_half, agent, prefix="HONOR: "), _guarded(ack_half, agent))
    if args[2:] == ["--triage"]:
        triage_step(code)
    return code


if __name__ == "__main__":
    sys.exit(main())
