#!/usr/bin/env python3
"""closure-evidence-gate.py — refuse a completed close whose outcome rows are not evidenced ().

CLI over gates/closure_evidence.py, which holds the format, the checks and the
measured incident behind them. iteration-close.sh do_verify runs this before
the status write, for every completed close by every agent and Body.
aspirations-verify Q1 runs the same command earlier, so the closer sees a
refusal while it still has the evidence in hand.

WHICH NOTE IT READS. It reads the note that will be the closure evidence once
this close lands:
  1. --outcome-note-file, if given: it rides the status write and REPLACES the
     record's note (the daemon's companion-note path, g-358-36);
  2. else the record's outcome_note: closure-evidence-write never clobbers a
     one-shot goal's note, so a note already there (a worker's Phase 3.9) is
     the one that stays;
  3. else the summary (--summary-file, or stdin with --summary-stdin): do_verify
     writes it after the status write when the record has none.
Checking any other note would check a text that never lands.

THE STORE. A governed path is probed with the storage backend's stat, the
same call `backend-cat.sh head` makes. Which paths are machine-local (session
scratch, temp, .history) comes from the backend's own _machine_local policy, so
this gate and the sync walk agree on what the store can ever hold.

THE RECORD. It comes from the per-goal aspirations-query.sh projection, and
falls back to the whole-aspiration aspirations-read.sh when the query does not
return exactly one record. load_goal says why, with the measured latency.

THE CARRIERS (g-375-162). Each NOT MET row's carrier is looked up with the
same per-goal query, and a lookup that fails is a warning (carrier_lookup). A
refusal's JSON line carries `remedy`, the fix commands the refusal prints, so
verify-preflight prints them as well.

THE ADVISORY (g-375-52). Whatever the verdict, the note it read is also
checked for session-scratch citations that lack their inline lines or a host.
The advisory goes to STDERR, because do_verify sends stdout to a log and lets
stderr through to the closer, and it is also recorded in the JSON line as
scratch_citations so its firing rate can be counted from that log. A check
that faulted is recorded as scratch_advisory_error, so a skip never counts as
quiet. It never changes the rc.

--pre-pass (g-115-13103). do_verify runs this gate once more, before the
domain suite, when the suite is about to run. A refusal there is the refusal
below, printed and logged the same way. Anything else returns 0 and prints and
logs nothing, because the run after the suite logs the close's verdict.

THE RE-READ HOLD (g-378-19326). A MET row that the independent re-read
(gates/closure_reread.py) flags refuses a completed close of a one-off goal with
declared outcomes until the note settles
it: the row shows the clause, reads NOT MET, or is answered by a REREAD line that
quotes the note and that the reader, asked once more, finds the clause in
(g-378-19768). With nothing cached from the pre-flight, the close reads the note
itself. --override does not lift a hold: its REREAD answer is the checkable form
of "the reader is wrong" (guard-5593). A reader that fails holds nothing.

rc: 0 = pass / noop / override / gate error (fail-open, guard-142).  3 = REFUSED.
A --summary-file or --outcome-note-file that cannot be read is REFUSED, never
failed open (g-306-830): that fault is the caller's, and a check that could
not read its evidence has not run.
Never 1: Python exits 1 on any uncaught exception, so a refusal on 1 would be
indistinguishable from a crash or an unimportable module, and the caller would
refuse every close whenever this gate cannot run (guard-5430). do_verify
refuses only on 3 and warns and proceeds on any other non-zero rc.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

# No fallbacks on these imports (guard-391): one that fails crashes the gate
# with rc 1, which do_verify reports as a fault and proceeds past.
from gates.closure_evidence import (  # noqa: E402
    advisory_text, evaluate, open_claim_text, open_claims, refusal_text, remedy_lines,
    scratch_citations)
from _paths import PROJECT_ROOT, WORLD_DIR, META_DIR, SESSIONS_DIRNAME, agents_root  # noqa: E402
from _gate_log import log as _gate_log  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  guard-580/581: never a bare "bash"

GATE_ID = "closure-evidence-gate"
REFUSED = 3


def _run_json(script: str, *args: str):
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=120)
        return json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else None
    except Exception:
        return None


def load_goal(goal_id: str, source: str) -> dict:
    """The goal record, or {} (fail-open).

    The per-goal query first: 2.1 s against 45.6 s for reading the whole
    aspiration, measured on an asp-115 goal, and this runs on every completed
    close. Its projection carries every field read here (outcome_note,
    verification, recurring, participants) whenever the record has them, which
    was checked against guard-1755. It is union-only (both queues), so when an
    id matches in both, the source-exact aspiration read settles it. A re-homed goal
    matches twice as well (the live row and the superseded stub grooming leaves under
    the aspiration its id names), so the stub is dropped first: that read would return
    it, and its note holds no rows."""
    if not re.match(r"^g-\d+-", goal_id or ""):
        return {}
    recs = _run_json("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    if isinstance(recs, list) and len(recs) == 1 and isinstance(recs[0], dict):
        return recs[0]
    if isinstance(recs, list):
        live = [r for r in recs if isinstance(r, dict) and r.get("status") != "superseded"]
        if len(live) == 1:
            return live[0]
    data = _run_json("aspirations-read.sh", "--source", source,
                     "--id", "asp-" + goal_id.split("-")[1])
    rec = data if isinstance(data, dict) else (data[0] if isinstance(data, list) and data else None)
    for g in (rec or {}).get("goals") or []:
        if isinstance(g, dict) and g.get("id") == goal_id:
            return g
    return {}


def carrier_lookup(carriers_json: str | None, goal_json: str | None):
    """status(goal_id) for the per-row carrier check (): the goal's
    status, None when no record has the id, and a raise when it cannot look,
    which the check turns into a warning. The per-goal query is union-only, so
    an id can match in both queues, and a live match in either counts: the
    residual-work gate reads both queues too. Where this box does not own the
    agent queue, which on a worker Body is every queue, the endpoint refuses an
    empty identity lookup as an unverified absence (agent_queue_unverified_empty,
    rc 1). So there a carrier id that matches nothing is a warning, while a
    record that comes back is judged by its status.

    --carriers-json is the test seam, {goal_id: status or null}, and an id it
    lacks raises. A --goal-json run without it looks nothing up, so no test
    reads the live store."""
    if carriers_json:
        table = json.loads(Path(carriers_json).read_text(encoding="utf-8"))

        def from_table(gid: str):
            if gid not in table:
                raise LookupError(f"{gid} is not in --carriers-json")
            return table[gid]
        return from_table
    if goal_json:
        return None
    cache: dict = {}

    def from_store(gid: str):
        if gid not in cache:
            recs = _run_json("aspirations-query.sh", "--goal-field", "id", gid, "--full")
            if not isinstance(recs, list):
                raise LookupError("no record list: a failed query, or an absence this box "
                                  "cannot verify")
            from gates.residual_work import ACTIVE_STATUSES
            found = [r.get("status") for r in recs if isinstance(r, dict)]
            cache[gid] = next((s for s in found if s in ACTIVE_STATUSES),
                              found[0] if found else None)
        return cache[gid]
    return from_store


def pick_note(goal: dict, outcome_note_file: str | None, summary: str) -> tuple[str, str]:
    if outcome_note_file:
        return Path(outcome_note_file).read_text(encoding="utf-8", errors="replace"), \
            f"--outcome-note-file {outcome_note_file} (it replaces the record's note)"
    record = str(goal.get("outcome_note") or "")
    if record.strip():
        return record, ("the record's outcome_note. It stays, because a close never "
                        "overwrites it; a --summary/--summary-file would not be written")
    if summary.strip():
        return summary, "the close's --summary text (the record has no outcome_note yet)"
    return "", "nothing: the record has no outcome_note and the close passed no summary"


def _roots() -> dict:
    agents = None
    try:
        agents = agents_root()
    except Exception:
        agents = None
    return {"project": Path(PROJECT_ROOT), "world": WORLD_DIR, "meta": META_DIR,
            "agents": agents, "msys": os.name == "nt"}


def store_probe():
    """probe(path, kind) over the real backend. Framework paths and directories
    are local-only; governed files go to the store unless machine-local."""
    try:
        from storage_backend import get_backend
        backend = get_backend()
    except Exception:
        backend = None
    machine_local = getattr(backend, "_machine_local", None)

    def probe(path: Path, kind: str) -> dict:
        local = path.exists()
        info = {"local": local, "is_dir": path.is_dir(), "machine_local": False, "store": local}
        if kind != "governed" or info["is_dir"]:
            return info
        if backend is None:
            info["store"] = None  # no backend: the store is unknown, never "absent"
            return info
        if machine_local is not None and machine_local(path):
            info["machine_local"] = True
            return info
        try:
            info["store"] = backend.stat(path) is not None
        except Exception:
            info["store"] = None  # store unreadable: a warning, never a refusal
        return info
    return probe


def _log_override(payload: dict) -> None:
    # Resolved at call time with a test seam, the close-review-gate lesson: a
    # test that exercises the override must not append to the production ledger.
    root = os.environ.get("CLOSURE_EVIDENCE_LEDGER_DIR", "").strip() or WORLD_DIR
    if root is None:
        return
    ledger = Path(root) / "closure-evidence-overrides.jsonl"
    try:
        with open(ledger, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"{GATE_ID}: override ledger write failed: {e}", file=sys.stderr)


def _emit(decision: str, goal_id: str, override: str | None = None, **fields) -> None:
    # "error" is this gate's own word for "could not complete, allowed"; the telemetry
    # enum has no such value (the bare string was coerced to fail_open, reason dropped).
    faulted = decision == "error"
    try:
        _gate_log(GATE_ID, "fail_open" if faulted else decision,
                  caller="iteration-close.sh do_verify",
                  trigger_matched=(decision in ("block", "override")),
                  payload={"goal_id": goal_id}, override_reason=override,
                  gate_error=fields.get("reason") if faulted else None)
    except Exception:
        pass
    if override:
        _log_override({"ts": datetime.now().isoformat(timespec="seconds"), "gate": GATE_ID,
                       "goal_id": goal_id, "justification": override,
                       "agent": os.environ.get("MIND_AGENT"),
                       "session_id": os.environ.get("MIND_SID"),
                       "problems": fields.get("problems")})
    if decision == "error":  # do_verify logs stdout, so say it where the closer reads
        print(f"{GATE_ID}: {goal_id} closure evidence NOT checked, fail-open: "
              f"{fields.get('reason')}", file=sys.stderr)
    # ASCII-escaped: a cp1252 stdout cannot encode every character an outcome
    # excerpt carries, and a raise here would crash the gate out of its verdict.
    print(json.dumps({"gate": GATE_ID, "decision": decision, "goal_id": goal_id, **fields},
                     ensure_ascii=True))


def scratch_advisory(goal_id: str, note: str) -> tuple[list, str, str]:
    """(findings, stderr text, error) for the  advisory. Never raises:
    the verdict outranks it, and a crash here exits 1, which do_verify reads as
    a gate fault and proceeds past, so a refusal would be lost with it. The
    error is returned so the JSON line can tell a skipped check from a quiet
    one (guard-2421)."""
    try:
        host = socket.gethostname()
        found = scratch_citations(note, sessions_dirname=SESSIONS_DIRNAME, hostname=host)
        return found, (advisory_text(goal_id, found, host) if found else ""), ""
    except Exception as e:
        return [], f"{GATE_ID}: session-scratch advisory skipped ({e})", str(e)


def _advise(text: str) -> None:
    if text:
        print(text, file=sys.stderr)


def reread_advisory(goal_id: str, goal: dict, note: str, call: bool, *, started: float,
                    note_source: str = "", stored: bool = False, source: str = "world",
                    worker: bool = False) -> tuple[dict, str, list]:
    """(JSON fields, stderr text, held rows) for the  re-read and its hold
    (g-378-19326). Never raises, and imports its module here: a fault in it costs the re-read,
    never the verdict, where an import failure at the top of this file would exit 1 and skip the
    whole gate. call=False (every run but --reread-call) reads only a cached answer, so the close
    waits on no model, unless the hold applies to it. A held row is a flagged row the note does
    not settle (closure_reread.settle); a fault before that point holds nothing. started is when
    this run began (time.monotonic()): its model calls all end DEADLINE_S later."""
    try:
        from gates import closure_reread
        deadline = started + closure_reread.DEADLINE_S
        findings, checked, skipped, error, meta = closure_reread.reread(goal, note, WORLD_DIR,
                                                                        deadline, call=call)
        fields: dict = {}
        if findings:
            fields["reread_rows"] = findings[:8]
        if checked:
            fields["reread_checked"] = checked
        if skipped:
            fields["reread_skipped"] = skipped
        if error:
            fields["reread_advisory_error"] = error
        if meta.get("cached"):
            fields["reread_cached"] = True
        elif "secs" in meta:
            fields["reread_secs"] = meta["secs"]
        held: list = []
        answered: list = []
        if meta.get("hold"):
            fields["reread_hold_on"] = True
            held, answered = closure_reread.settle(goal, note, findings, meta["cfg"], deadline)
            if answered:
                fields["reread_answered"] = answered
        if held:
            # The whole set, untruncated, so a later reader can test the hold (guard-5593).
            fields["reread_hold"] = held
            try:
                fields["hold_remedy"] = closure_reread.hold_lines(goal_id, held, note, stored=stored,
                                                                  source=source, worker=worker)
                text = closure_reread.hold_text(GATE_ID, goal_id, held, note_source,
                                                fields["hold_remedy"])
            except Exception as e:  # guard-3803: a bug in the message must not cancel the hold
                fields["hold_remedy"] = []
                text = (f"{GATE_ID}: HELD. {goal_id}: re-read rows "
                        f"{', '.join(str(f.get('row')) for f in held)} are not settled (message failed: {e})")
        elif answered:
            text = closure_reread.answered_text(GATE_ID, goal_id, answered)
        else:
            text = closure_reread.advisory_text(GATE_ID, goal_id, findings, checked)
        if error:
            text = (text + "\n" if text else "") + f"{GATE_ID}: re-read advisory not checked ({error})"
        return fields, text, held
    except Exception as e:
        return ({"reread_advisory_error": f"advisory fault: {e}"},
                f"{GATE_ID}: re-read advisory skipped ({e})", [])


class NoteFileUnreadable(Exception):
    """A note file the caller named cannot be read: the caller's fault, so the gate refuses ()."""

    def __init__(self, flag: str, path: str, why: OSError):
        super().__init__(f"{flag} {path} cannot be read ({why.strerror or why})")
        self.flag, self.path = flag, path


def _read_named(flag: str, path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise NoteFileUnreadable(flag, path, e) from e


def _refuse_unreadable(args, err: NoteFileUnreadable) -> int:
    """Refuse a close whose named note file cannot be read. It passed unchecked, logged fail_open, before
    g-306-830; only the gate's own faults fail open (guard-142)."""
    problem = str(err)
    remedy = (f"write {err.path} first, or name the file you did write (a relative path is read from the "
              f"directory the gate runs in: the Mind root for iteration-close and verify-preflight), then "
              f"re-run with {err.flag}")
    fields = {"note_source": f"{err.flag} {err.path}, which cannot be read", "problems": [problem],
              "warnings": [], "reason": "the named note file cannot be read", "status": args.status,
              "unreadable_note": err.path}
    if args.override:
        _emit("override", args.goal, override=args.override, **fields)
        return 0
    print(f"{GATE_ID}: REFUSED. {args.goal} status was NOT changed: {problem}. Fix: {remedy}.", file=sys.stderr)
    _emit("block", args.goal, remedy=[remedy], **fields)
    return REFUSED


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("--outcome-note-file", default=None)
    ap.add_argument("--summary-file", default=None)
    ap.add_argument("--summary-stdin", action="store_true",
                    help="read the close's summary text from stdin (do_verify's path)")
    ap.add_argument("--override", default=None,
                    help="justification; turns a refusal into a logged pass")
    ap.add_argument("--goal-json", default=None, help="goal record JSON path (tests)")
    ap.add_argument("--carriers-json", default=None,
                    help="carrier statuses {goal_id: status|null} (tests); see carrier_lookup")
    ap.add_argument("--pre-pass", action="store_true",
                    help="do_verify's check before the domain suite (g-115-13103): only a "
                         "refusal prints or logs")
    ap.add_argument("--status", default="completed", choices=("completed", "skipped"),
                    help="the status the close writes. skipped runs only the open-goal check "
                         "(g-115-14972): a skip owes no evidence table")
    ap.add_argument("--reread-call", action="store_true",
                    help="let the independent re-read call its model (verify-preflight); without "
                         "it only an answer cached for this note is read (g-378-18046)")
    ap.add_argument("--notify-goal", action="store_true",
                    help="a refusal also leaves one line on the goal (do_verify passes it; a "
                         "preflight does not, so checking a draft note writes nothing) (g-378-18534)")
    args = ap.parse_args(argv)
    started = time.monotonic()
    # Drain stdin FIRST: do_verify pipes the summary in, and an early return
    # below must not leave the writer on a closed pipe. Bytes decoded as UTF-8:
    # under a cp1252 locale sys.stdin.read() raised on a curly quote (byte 0x9d),
    # and the uncaught exit 1 read as a REFUSAL of a note that passes.
    stdin_summary = (sys.stdin.buffer.read().decode("utf-8", "replace")
                     if args.summary_stdin else "")

    # A note file the caller names is read first, before any step that can fail open (, guard-3072).
    try:
        if args.summary_file:
            _read_named("--summary-file", args.summary_file)
        if args.outcome_note_file:
            _read_named("--outcome-note-file", args.outcome_note_file)
    except NoteFileUnreadable as e:
        return _refuse_unreadable(args, e)

    if args.goal_json:
        try:
            goal = json.loads(Path(args.goal_json).read_text(encoding="utf-8"))
        except Exception:
            goal = {}
    else:
        goal = load_goal(args.goal, args.source)
    if not goal:
        if not args.pre_pass:
            _emit("error", args.goal, reason="goal record unavailable, fail-open")
        return 0

    try:
        summary = stdin_summary
        if args.summary_file:
            summary = Path(args.summary_file).read_text(encoding="utf-8", errors="replace")
        note, note_source = pick_note(goal, args.outcome_note_file, summary)
        # A note that says the goal is still open refuses a completed AND a skipped
        # close (). It is checked first and refuses on its own, because a
        # recurring goal or one with no outcomes makes evaluate() a noop.
        claims = open_claims(note, args.goal)
        if args.status == "skipped":
            result = {"decision": "pass", "problems": [], "warnings": [],
                      "reason": "skipped close: the open-goal check only"}
        else:
            result = evaluate(goal, note, roots=_roots(), probe=store_probe(),
                              carrier_status=carrier_lookup(args.carriers_json, args.goal_json))
        if claims:
            result = dict(result, decision="block", problems=[
                f"the note says the goal itself is still open: \"{h['match']}\""
                for h in claims] + list(result.get("problems") or []))
    except Exception as e:  # our own fault: never a refusal (guard-142)
        if not args.pre_pass:
            _emit("error", args.goal, reason=f"gate fault: {e}")
        return 0
    if args.pre_pass and (result["decision"] != "block" or args.override):
        return 0  # the run after the suite logs this verdict

    fields = {"note_source": note_source, "problems": result.get("problems"),
              "warnings": result.get("warnings"), "reason": result.get("reason"),
              "status": args.status}
    if claims:
        fields["open_claims"] = claims[:4]
    found, advice, advice_error = scratch_advisory(args.goal, note)
    if found:
        fields["scratch_citations"] = found
    if advice_error:
        fields["scratch_advisory_error"] = advice_error
    # pick_note's own test: with no --outcome-note-file, a record note is the one
    # checked, and only that note can be fixed by appending to it.
    stored = not args.outcome_note_file and bool(str(goal.get("outcome_note") or "").strip())
    # A worker Body is handed the release for a NOT MET row, not a carrier filing
    # (closure_evidence.worker_release_lines). BODY_ROLE is the discriminator the
    # close writer itself stamps completed_by_role from.
    worker = os.environ.get("BODY_ROLE", "") == "worker"
    reread_text, held = "", []
    if not args.pre_pass and args.status == "completed":
        rr_fields, reread_text, held = reread_advisory(args.goal, goal, note, args.reread_call,
                                                       note_source=note_source, stored=stored,
                                                       source=args.source, worker=worker,
                                                       started=started)
        fields.update(rr_fields)
    if result["decision"] != "block" and not held:
        _emit(result["decision"], args.goal, **fields)
        _advise(advice)
        _advise(reread_text)
        return 0
    if args.override and not held:
        _emit("override", args.goal, override=args.override, **fields)
        _advise(advice)
        _advise(reread_text)
        return 0
    if args.override:  # it lifts the table's refusal, never a re-read hold ()
        fields["override_not_applied"] = "a re-read hold is settled in the note, not by --override"
    elif result["decision"] == "block":
        try:
            fields["remedy"] = remedy_lines(args.goal, result, goal=goal, note=note, stored=stored,
                                            source=args.source, worker=worker)
        except Exception as e:  # the commands are help; their fault must not cost the refusal
            fields["remedy"], fields["remedy_error"] = [], str(e)
        remedy = fields["remedy"]
        try:
            if claims:  # the release is the fix, not the table, so it leads ()
                text = open_claim_text(args.goal, args.status, claims, note_source,
                                       stored=stored, source=args.source)
            else:
                text = refusal_text(args.goal, result, note_source, remedy=remedy, stored=stored)
        except Exception as e:  # guard-3803: a bug in the message must not cancel the refusal
            text = f"{GATE_ID}: REFUSED. {args.goal}: {result.get('problems')} (message failed: {e})"
        print(text, file=sys.stderr)
    if held:  # a hold is a refusal, so it also comes before the advisory ()
        _advise(reread_text)
    _advise(advice)  # after the refusal, which must stay the first screen ()
    if not held:
        _advise(reread_text)
    _emit("block", args.goal, **fields)
    if args.notify_goal:
        _tell_goal(args.goal, args.source, result, held)
    return REFUSED


def _tell_goal(goal_id: str, source: str, result: dict, held: list) -> None:
    """One line on the goal for this refusal (), keyed on its shape so a re-run that
    changes only numbers or quoted text adds nothing. A fault here never costs the refusal."""
    try:
        from gates.notify_goal import notify_refusal
        problems = [str(p) for p in result.get("problems") or []] if result.get("decision") == "block" else []
        problems += [f"the re-read holds row {h.get('row')}" for h in held]
        if not problems:
            return
        shape = "|".join(sorted(re.sub(r"\d+|\"[^\"]*\"|'[^']*'", "#", p)[:80] for p in problems))
        more = f" (+{len(problems) - 3} more)" if len(problems) > 3 else ""
        notify_refusal(goal_id, GATE_ID, shape,
                       f"a close was refused: {'; '.join(p[:160] for p in problems[:3])}{more}. "
                       "That close changed nothing on the goal.", source=source)
    except Exception as e:  # telling is not part of the verdict
        print(f"{GATE_ID}: {goal_id} was not told of the refusal ({e})", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
