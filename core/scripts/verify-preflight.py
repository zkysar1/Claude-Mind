#!/usr/bin/env python3
"""verify-preflight.py — a goal's mechanical verify checks in ONE call ().

THE COST IT REMOVES. aspirations-verify had the closer run each mechanical check
as its own tool call, most of them followed by a checkpoint write and a diary
line. None of them needs judgement to RUN; the judgement is reading their
verdicts and choosing the status. On a worker Body every tool call is a model
call, and the close phase measured a median of 16 of them (10 closes,
2026-09-27; the per-script counts are in g-375-48's progress note).

WHAT IT RUNS. The canonical scripts, never a re-implementation, so each gate
keeps its own semantics and its own ledger rows:

  checks            verify-check-eval.sh --goal <id> --all
  closure-evidence  closure-evidence-gate.py --goal <id> --source <s> [--summary-file | --summary-stdin]
                    [--status skipped]
  deferred-outcomes aspirations-query.sh --goal-field id <id> --full, then gates.deferred_outcomes.evaluate
                    on the record: the check the daemon runs when the status is written, read here before
                    the write and never making it (g-115-15631)
  cited-commits     the same record read, then gates.cited_commit_landing.evaluate on the note: each MET
                    row's product-repo commit, read against that repo's published refs and its forge;
                    FAIL only when both say it is on no remote ref (g-378-19397)
  promise-ids       the same note and each .md file it cites, read by gates.promise_ids: a phrase saying a goal
                    is not filed yet or an ask is on the board must have its goal or board post id in the same
                    sentence. FAIL only on one this unit wrote with no id; an id the store lacks is a warning
                    (g-378-19396)
  artifact          each --artifact is a file on this box, last modified at or after this
                    unit's claim (a warning when not, never a refusal)
  positive-state    positive-state-gate.py --claim --evidence    (only with --claim)
  q4                q4-provenance-sample.sh --goal --artifact... --json    (only with --artifact)
                    [--authored-against BASELINE: grade only what ONE artifact adds to it]
  q1                derived: the table passed, every artifact exists, and
                    positive-state did not fail

Every check runs even when an earlier one failed, so one verdict lists every
finding and the closer fixes them all before a single re-run.

A CLOSE THAT IS NOT COMPLETED (g-378-18265, g-378-18780). iteration-close.sh hands the
closure-evidence gate the status it is about to write: a skipped close runs only the
gate's open-goal check (g-115-14972), since a moot goal has no outcome to evidence, and
a blocked close runs no closure-evidence gate at all. The daemon checks
deferred_outcomes, and close-review (whose entity diff is the fidelity line) judges a
close, only when the status is completed. A pre-flight that judged every note as a
completed close read FAIL on a moot goal's NOT MET rows and on a short blocked note, and
printed a release as the fix (measured on g-374-1432, 2026-12-11: rc 3 here, rc 0 from
the gate under --status skipped). So pass --status with the status the close will write.
skipped passes it to the gate: the table line reads SKIPPED with the gate's own reason,
and the one refusal left (the note says the goal itself is still open) is a FAIL whose
fix is the release. blocked calls no gate and reads SKIPPED. Under both,
deferred-outcomes, cited-commits and fidelity read SKIPPED. SKIPPED is never PASS: no
table was checked, so Q1 stays OPEN for the closer to judge and nothing records a Q1
pass for a goal that did not succeed.

STATE WRITES. guard-1867: a step replaced by a script keeps every write the step
made. So this makes the writes the replaced skill steps made, through the same
wrappers: the phase_progress checkpoint keys (loop-state-save.sh update), their
diary lines (execution-diary.sh append), and a verification_gap in the sensory
buffer (wm-append.sh) for a positive-state or Q4 failure. The checkpoint keys are
not only for a resumed verify: iteration-close.sh --phase verify copies them onto
the goal as verify_verdict, which the review of worker closures reads. A failed
write is reported and never changes a verdict. A checkpoint that anchors ANOTHER
goal is left alone, since those keys would land on that goal's record, and
--no-write runs everything with no write at all (a reader, a reviewer, a goal
you are not closing). This writes NO goal status: the
status is the closer's judgement, and its write belongs to
iteration-close.sh --phase verify (guard-2523).

RECORD MODE (--record-q2 "<failure mode>" / --record-q3 unit|integration). Q2 and Q3
are the closer's judgement, but their two writes each were typed by hand: the
phase_progress keys (q2_passed + q2_failure_mode_checked, q3_scope) and the diary
row ("Q2 passed: failure-mode=...", "Q3 scope: ..."). Either flag makes those
writes through the Writer, in the skill's order, and runs no check, so it prints no
verdict. A checkpoint anchoring another goal is left alone here too, and a missing
one keeps nothing: both read "not written", never "wrote", and the diary row is made
either way. rc 4 = a write failed.

ARTIFACT CURRENCY. Q1's artifact is copied onto the goal verbatim as
verify_verdict.q1_artifact, and a file left by an EARLIER run (the previous
occurrence of a recurring goal's log) passes the existence check, so the record
could name a file this execution did not produce. A found artifact whose mtime is
before the checkpoint's selected_at, this unit's claim, therefore draws a warning,
and a diary line when Q1 passes, since the copy is made either way. It answers AGE
and never correctness: a unit may legitimately cite an earlier file, and a file
whose mtime a sync or a touch refreshed reads as current, so no warning is not
proof. Only mtime is compared, so file names and their order play no part. The
anchor is the checkpoint's selected_at, which is not always this claim's time. A
re-anchor after the claim (loop-state-save, init from a goal id) is later, so a
current file can look earlier. And the claim re-initialises the checkpoint only
when it anchors a different goal (aspirations-claim.sh), so a recurring goal
re-claimed over its previous occurrence's checkpoint keeps that occurrence's
earlier time, and that occurrence's log reads as current. When the claim time
cannot be read for THIS goal (no checkpoint, a checkpoint anchoring another goal,
a selected_at that is not a time), the line says "currency not checked" and never
reads as current. A pair written by hand (the OPEN case in the verify skill) is
checked only when the same file is also passed as --artifact.

VERDICTS. PASS; FAIL; SKIPPED, which means the check did not apply and is NOT
evidence (a Q4 "skipped" is not a pass); OPEN, for Q1 when the table check did
not apply, so the closer judges Q1; ERROR, which means the check could not run
and is never a pass. Each gate's verdict is read from its output, never from its
exit code alone (the Q4 sampler exits 0 for pass AND for skipped).

rc: 0 = no FAIL and no ERROR, 3 = at least one FAIL, 4 = no FAIL but at least
one ERROR, 2 = usage. Never 1 for a refusal: Python exits 1 on an uncaught
exception, and a refusal must not look like a crash (the closure-evidence gate's
contract, guard-5430).
"""
from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import shlex
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

# No fallbacks on these imports (guard-391): a failed import is a crash, rc 1.
from _paths import PROJECT_ROOT, WORLD_DIR, agent_dir, resolve_file_path  # noqa: E402
from _path_roots import read_paths_conf  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  guard-580/581: never a bare "bash"
from gates import cited_commit_landing, closure_evidence, promise_ids  # noqa: E402
from gates.deferred_outcomes import (  # noqa: E402  the carrier-side completion check has one home
    evaluate as deferred_outcomes_evaluate, remedy_lines as deferred_outcomes_remedy,
    unaddressed_lines as deferred_outcomes_lines)


def _crv():
    """close-review-verdict.py, loaded by path (its filename is hyphenated), so the
    fidelity check CALLS the review-time engine instead of keeping a second copy of
    its entity extractor. One definition each of named_entities and source_fidelity is
    the whole point of outcome 3."""
    cached = sys.modules.get("close_review_verdict")
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        "close_review_verdict", SCRIPT_DIR / "close-review-verdict.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["close_review_verdict"] = mod
    spec.loader.exec_module(mod)
    return mod


def _cri():
    """close-review-inputs.py, loaded by path, for the same reason: source_text is
    ONE definition of how a close builds its source, and this check reads that same
    source rather than re-assembling it."""
    cached = sys.modules.get("close_review_inputs")
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        "close_review_inputs", SCRIPT_DIR / "close-review-inputs.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["close_review_inputs"] = mod
    spec.loader.exec_module(mod)
    return mod


def _gate():
    """close-review-gate.py, loaded by path, to read the goal record (load_goal) and
    the closer's sid (CLOSER_FIELDS) exactly as the review does — so a fidelity diff
    at close time and the same diff at review time agree on who signed the note."""
    cached = sys.modules.get("close_review_gate")
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        "close_review_gate", SCRIPT_DIR / "close-review-gate.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["close_review_gate"] = mod
    spec.loader.exec_module(mod)
    return mod

PASS, FAIL, SKIPPED, OPEN, ERROR = "PASS", "FAIL", "SKIPPED", "OPEN", "ERROR"
RC_FAIL, RC_ERROR, RC_USAGE = 3, 4, 2
TIMEOUT_S = 540  # per check; outlasts closure_reread.DEADLINE_S, the closure-evidence gate's model calls ()

Runner = Callable[[List[str], Optional[str]], Tuple[Optional[int], str, str]]


def run_script(argv: List[str], stdin_text: Optional[str] = None) -> Tuple[Optional[int], str, str]:
    """(rc, stdout, stderr) of one script, run from the project root as the close
    path runs it. A spawn failure or a timeout is rc None, which reads as ERROR."""
    try:
        p = subprocess.run(argv, input=stdin_text, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(PROJECT_ROOT),
                           timeout=TIMEOUT_S)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return None, "", f"{type(e).__name__}: {e}"


def parse_json(out: str):
    """The JSON object a gate printed: its whole stdout (pretty-printed), else its
    last line that parses. None when there is none, which reads as ERROR."""
    text = (out or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def verdict(check: str, state: str, summary: str, findings=None, remedy=None, **data) -> dict:
    return {"check": check, "state": state, "summary": summary,
            "findings": list(findings or []), "remedy": remedy, "data": data}


def unreadable(check: str, rc, out: str, err: str, why: str = "") -> dict:
    """ERROR for output this script cannot read. It prints the SHAPE it got rather
    than guessing at it (guard-2298)."""
    d = parse_json(out)
    shape = (f"keys {sorted(d)[:8]}" if isinstance(d, dict)
             else f"{type(d).__name__}" if d is not None else f"{len(out or '')} bytes, no JSON")
    tail = (err or "").strip().splitlines()[-1:] or [""]
    return verdict(check, ERROR, f"could not read its verdict (rc={rc}, {shape}){why}",
                   findings=[tail[0][:200]] if tail[0] else [],
                   remedy="run the check directly and read its output")


def check_structured(goal_id: str, run: Runner) -> dict:
    rc, out, err = run(bash_cmd(SCRIPT_DIR / "verify-check-eval.sh", "--goal", goal_id, "--all"), None)
    d = parse_json(out)
    if not isinstance(d, dict) or not isinstance(d.get("flags"), list):
        return unreadable("checks", rc, out, err)
    flags = d["flags"]
    total, passed = d.get("checks_total") or 0, d.get("checks_passed") or 0
    strings = len(d.get("string_checks") or [])
    tail = (f"; {strings} string check(s) are yours to judge in Q1-Q3"
            if "has_string_checks" in flags else "")
    if "goal_not_found" in flags:
        return verdict("checks", ERROR, "goal not found in world, agent or archive")
    if "checks_failed" in flags:
        failing = [f"check {i} ({r.get('type')}): {r.get('reason')}"
                   for i, r in enumerate(d.get("results") or [], start=1)
                   if not r.get("passed") and r.get("evaluable", True)]
        return verdict("checks", FAIL, f"{len(failing)} of {total} structured check(s) failed{tail}",
                       failing, "finish the work each failing check names. A check that is itself "
                       "wrong is corrected in the goal's verification.checks, never skipped",
                       passed=passed, total=total)
    if "checks_empty" in flags:
        return verdict("checks", SKIPPED, f"no structured checks[], so Q1-Q4 decide{tail}")
    if "checks_unevaluatable" in flags:
        return verdict("checks", SKIPPED, f"{d.get('unevaluatable_count')} of {total} structured "
                       f"check(s) could not be evaluated (schema, not failure), so Q1-Q4 decide{tail}",
                       passed=passed, total=total)
    if d.get("all_passed") is True:
        return verdict("checks", PASS, f"{passed}/{total} structured check(s) passed{tail}",
                       passed=passed, total=total)
    return unreadable("checks", rc, out, err, why=f", flags {flags}")


# THE CLOSE'S NEXT STEP (2026-11-26). Measured over the 24 h to 2026-11-26T03:00Z on eleven worker Bodies: 533 reads
# of the close scripts' source, about 360 of them by Bodies working out how to close an unrelated goal; 149 came within
# an hour of a run of this pre-flight. 62 of its 83 runs passed no --summary-file, so the table check read an empty
# record and its fix said to write the outcome note, which a worker never writes (worker-loop Phase 3.9 keeps the
# narrative in a file); a PASS named no close command. So a run that checked no note names --summary-file, a run that
# checked the file names the file, and a PASS prints the close command. It ran first as a trial behind a session-dir
# marker on four of the eleven Bodies. Their reads of the close scripts' source went from 326 in the 24 h before it to
# 126 in the 24 h to 2026-11-28T10:35Z (12.1 to 4.5 per close run), while the seven Bodies without it went from 258 to
# 263, so the marker was retired (2026-11-28) and this is the behaviour for every agent.
TABLE_ROWS = ("one `OUTCOME <n>: MET — <measured value>. Source: <...>` row per outcome, or "
              "`NOT MET — <gap>; deferred to <live goal>` (goal-schemas.md § Closure Evidence Table)")


# A WORKER PASSES ITS FILE. Measured over the 53 h to 2026-11-27T08:27Z on eleven worker Bodies: 93 of 133 runs of
# this pre-flight passed no --summary-file, and 30 of those refused a table they never read ("Note checked: nothing");
# 122 reads of the close scripts' source came in the 45 min after those 30. A worker keeps its table in its Phase 3.9
# file and never on the record, so a worker run that would write and names no file stops before any check and says
# which flag to pass. --no-write (a goal you are not closing) is unchanged.
WORKER_NEEDS_FILE = ("verify-preflight: a worker passes its Phase 3.9 narrative file: re-run this with --summary-file "
                     "<that file>. Without it the table check reads the goal record, where a worker's table never is, "
                     "so its verdict would not be about your rows. Nothing was checked or written.")


def worker_without_file(summary_file: Optional[str], write: bool) -> bool:
    """True for a run that would write, on a worker Body (BODY_ROLE=worker), with no --summary-file."""
    return write and not summary_file and os.environ.get("BODY_ROLE", "").strip().lower() == "worker"


YOUR_TEXT = "your --summary text"  # the note given as text, where a fix names what to correct


def table_fix(note: str, summary_file: Optional[str]) -> str:
    """The first line of a refused table's fix, for the note the gate actually checked."""
    if note.startswith("nothing"):
        return ("no note was checked: the record has no outcome_note and this run passed no --summary-file. "
                "Write the closure narrative to a file (worker-loop Phase 3.9) that opens with " + TABLE_ROWS
                + ", then re-run this with --summary-file <that file>. The close takes the same file as "
                "--narrative-file.")
    if note.startswith("the close's --summary"):
        return (f"correct the rows in {summary_file or YOUR_TEXT}: " + TABLE_ROWS
                + f". Then re-run this with the same {'--summary-file' if summary_file else 'flag'}.")
    return "write or correct the evidence table in the outcome note: " + TABLE_ROWS


def skipped_fix(goal_id: str, source: str, given: Optional[str]) -> str:
    """The fix for a skipped close the gate refused. A skip owes no evidence table, so the one refusal it can draw is
    the open-goal check (g-115-14972): the note says the goal itself is still open, and a pass that ended that way is
    a release, which is the gate's own fix for it, filled in for this goal."""
    where = given or "the outcome note"
    return ("a skipped close owes no evidence table, so this refusal is the open-goal check alone: the note says the "
            "goal itself is still open, which is a release and not a skip. If the goal is not finished, release it: "
            f"bash core/scripts/iteration-close.sh --phase verify --goal {goal_id} --status released --source {source} "
            "--outcome <deep|routine> --summary \"<what this pass did and what is left>\". If the goal is moot and "
            f"that line is stale, correct it in {where} (text in double quotes is not read), then re-run this "
            "with --status skipped.")


def check_closure_evidence(goal_id: str, source: str, summary_file: Optional[str], run: Runner,
                           status: str = "completed", summary: Optional[str] = None) -> dict:
    if status == "blocked":
        # iteration-close.sh asks the gate for completed and skipped closes only, and the gate takes no blocked
        # status: a blocked close owes no table ().
        return verdict("closure-evidence", SKIPPED, "did not apply: a blocked close runs no closure-evidence gate "
                       "(iteration-close.sh asks it for completed and skipped closes only)")
    # --reread-call: the independent re-read () calls its model here, while the note
    # can still change; the close's own run of the gate reads only the answer cached for it,
    # unless the re-read's hold applies ().
    argv = [sys.executable, str(SCRIPT_DIR / "closure-evidence-gate.py"), "--goal", goal_id,
            "--source", source, "--reread-call"]
    if summary_file:
        argv += ["--summary-file", summary_file]
    elif summary is not None:
        argv += ["--summary-stdin"]  # the text itself, as iteration-close.sh hands it over
    if status != "completed":
        # The gate's own default is completed, so a completed run keeps the call shape it has always made. A skipped
        # close runs one check only, and the close writer asks the gate for it the same way ().
        argv += ["--status", status]
    rc, out, err = run(argv, summary)
    d = parse_json(out)
    if not isinstance(d, dict) or "decision" not in d:
        return unreadable("closure-evidence", rc, out, err)
    note = d.get("note_source") or "?"
    warns = [f"warning: {w}" for w in (d.get("warnings") or [])]
    # The session-scratch advisory () speaks on the gate's stderr, which
    # this check reads only when the output is unreadable, so a closer running the
    # pre-flight never saw it while the note could still change. Each citation it
    # found also rides the JSON line and becomes a warning here (). A
    # faulted advisory is a warning too: a check that did not run is not a clean
    # note (guard-2421). So are entries of a shape this cannot read, since a crash
    # here would cost every other check's verdict (guard-2298).
    said = {"excerpt": "no lines inline beside it", "host": "the note names no host"}
    scratch = []
    try:
        for c in d.get("scratch_citations") or []:
            paths = c.get("paths") or []
            more = f" and {len(paths) - 2} more" if len(paths) > 2 else ""
            scratch.append(f"warning: paragraph {c.get('paragraph')} cites session scratch no other "
                           f"box can open: {', '.join(paths[:2])}{more} "
                           f"({'; '.join(said.get(m, m) for m in c.get('missing') or [])})")
    except (AttributeError, TypeError) as e:
        scratch = ["warning: the session-scratch advisory's entries could not be read "
                   f"({type(e).__name__}: {e}), so it is not shown"]
    else:
        if scratch:
            scratch.append("warning: keep each path above as a pointer; beside it, quote in backticks "
                           "the lines the claim rests on, and name the box as \"hostname "
                           f"{socket.gethostname()}\" (g-375-52, guard-7485)")
    warns += scratch
    if d.get("scratch_advisory_error"):
        warns.append("warning: the session-scratch advisory did not run "
                     f"({d['scratch_advisory_error']}), so its silence says nothing about the note")
    # The re-read speaks on stderr as well, so its rows become warnings the same way.
    reread = []
    try:
        for r in d.get("reread_rows") or []:
            clause = f" Clause: \"{r.get('clause')}\"." if r.get("clause") else ""
            reread.append(f"warning: an independent re-read reads OUTCOME {r.get('row')} as "
                          f"{r.get('verdict')}.{clause} {r.get('why') or ''}".rstrip())
        for a in d.get("reread_answered") or []:
            reread.append(f"warning: OUTCOME {a.get('row')} is answered by a quote from the note, which "
                          f"settles its hold: \"{a.get('quote')}\""
                          + (f" (the reader did not judge it: {a.get('unjudged')})" if a.get("unjudged") else ""))
    except (AttributeError, TypeError) as e:
        reread = ["warning: the re-read's rows could not be read "
                  f"({type(e).__name__}: {e}), so they are not shown"]
    else:
        if reread and d.get("reread_hold_on"):
            reread.append("warning: the re-read HOLDS this close while a row it flags is not shown in the "
                          "row, written NOT MET or answered by a REREAD line whose quote the reader accepts "
                          "(g-378-19326, g-378-19768)")
        elif reread:
            reread.append("warning: the re-read advises and never refuses. Where it is right, show the "
                          "clause in the row or write the row NOT MET with its carrier; it also flags "
                          "about one in seven rows that do show their clauses (g-378-18046)")
    warns += reread
    if d.get("reread_advisory_error"):
        warns.append("warning: the independent re-read did not run "
                     f"({d['reread_advisory_error']}), so its silence says nothing about the note")
    if rc == 3 and d["decision"] == "block":
        if status == "skipped":
            # A skip owes no table, so the one refusal it can draw is the open-goal check. The table's fix and the NOT
            # MET release are about rows this close never reads.
            return verdict("closure-evidence", FAIL, f"refused. Note checked: {note}",
                           list(d.get("problems") or []) + warns,
                           skipped_fix(goal_id, source, summary_file or (YOUR_TEXT if summary else None)))
        # The gate's fix commands, filled in for this goal (): the carrier
        # filing and the stored-note append. Printed as given, since a command's
        # here-document needs its closing word at column 0.
        fix = d.get("remedy")
        fix = [x for x in fix if isinstance(x, str)] if isinstance(fix, list) else []
        # A re-read hold () refuses on its own: its settle lines are the fix, and the
        # table's fix leads only when the table refused too.
        hold = d.get("reread_hold") if isinstance(d.get("reread_hold"), list) else []
        held = [f"OUTCOME {h.get('row')} is held: the independent re-read reads it {h.get('verdict')}"
                + (f"; the answer given did not count: {h.get('answer')}" if h.get("answer") else "")
                for h in hold if isinstance(h, dict)]
        hold_fix = d.get("hold_remedy")
        hold_fix = [x for x in hold_fix if isinstance(x, str)] if isinstance(hold_fix, list) else []
        problems = list(d.get("problems") or [])
        # A note file that cannot be read has no rows to correct, so the gate's own fix leads alone ().
        lead = fix if d.get("unreadable_note") else (
            [table_fix(note, summary_file)] + fix if problems or not held else [])
        what = "held by the independent re-read" if held and not problems else "refused"
        return verdict("closure-evidence", FAIL, f"{what}. Note checked: {note}",
                       problems + held + warns, "\n".join(lead + hold_fix))
    if rc == 0 and d["decision"] == "pass":
        if status == "skipped":
            # Not a PASS: no table was checked, so "every outcome row is evidenced" would be false, and a PASS would
            # let derive_q1 record a Q1 pass for a goal that did not succeed. SKIPPED leaves Q1 OPEN for the closer.
            return verdict("closure-evidence", SKIPPED, f"did not apply: {d.get('reason')} (it passed). "
                           f"Note checked: {note}", warns)
        return verdict("closure-evidence", PASS, f"every outcome row is evidenced. Note checked: {note}",
                       warns)
    if rc == 0 and d["decision"] == "noop":
        return verdict("closure-evidence", SKIPPED, f"did not apply: {d.get('reason')}", warns)
    if rc == 0 and d["decision"] == "error":
        return verdict("closure-evidence", ERROR, f"not checked: {d.get('reason')}")
    return unreadable("closure-evidence", rc, out, err, why=f", decision {d['decision']!r}")


# A record carrying none of these is the default six-key projection, which says nothing about a field it omits.
# The discriminator goal-field-append.read_goal applies (guard-1251); a test pins the two together.
FULL_RECORD_CANARIES = ("priority", "created_at", "participants", "verification", "description")


def check_deferred_outcomes(goal_id: str, source: str, run: Runner, status: str = "completed") -> dict:
    """The verification other goals pushed INTO this goal, read before the close is asked to answer for it.

    Built on gates.deferred_outcomes.evaluate, the very check the daemon runs when the status is written, so a
    FAIL here is the refusal the close would print and the two cannot disagree. It READS the record and nothing
    else: the status write is iteration-close.sh --phase verify's alone (guard-2523). SKIPPED means the close is
    not completed (the daemon checks no other), the goal holds no entries, or it is recurring and so is not
    checked at its close: not evidence either way (guard-5501).
    """
    name = "deferred-outcomes"
    if status != "completed":
        return verdict(name, SKIPPED, f"a {status} close is not checked: the daemon reads deferred_outcomes only when "
                       "the status written is completed (not evidence)")
    rc, out, err = run(bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"), None)
    rows = parse_json(out)
    if rc != 0 or not isinstance(rows, list):
        return unreadable(name, rc, out, err, why=", so the entries were not checked")
    rows = [r for r in rows if isinstance(r, dict)]
    if len(rows) > 1:
        # A same-id rehome leaves a superseded pointer beside the live copy (); the write addresses the live one.
        live = [r for r in rows if r.get("status") != "superseded"]
        rows = live if len(live) == 1 else rows
    read_it = f"bash core/scripts/aspirations-query.sh --goal-field id {goal_id} --full"
    if len(rows) != 1:
        return verdict(name, ERROR, f"the query returned {len(rows)} record(s) for {goal_id}, not one, so the "
                       "entries were not checked", remedy=f"read it directly: {read_it}")
    goal = rows[0]
    if not any(key in goal for key in FULL_RECORD_CANARIES):
        return verdict(name, ERROR, f"the query returned a projected record ({len(goal)} keys), and a projection "
                       "says nothing about a field it omits, so the entries were not checked",
                       remedy=f"read the stored record: {read_it}")
    result = deferred_outcomes_evaluate(goal)
    path, count = result["decision_path"], result["entry_count"]
    if path == "no-entries":
        return verdict(name, SKIPPED, "the goal holds no deferred_outcomes, so no goal pushed verification into it "
                       "(not evidence)")
    if path == "recurring-skip":
        return verdict(name, SKIPPED, "a recurring goal: its close does not check deferred_outcomes (not evidence)")
    fix = "\n".join(deferred_outcomes_remedy(goal_id, source))
    if path == "malformed":
        return verdict(name, FAIL, f"refused: {result['problem']}", [result["problem"]], fix)
    plural = "entry" if count == 1 else "entries"
    if result["would_block"]:
        n = len(result["unaddressed"])
        return verdict(name, FAIL, f"{n} of {count} {plural} unaddressed, so the close is refused",
                       deferred_outcomes_lines(result), fix, entries=count, unaddressed=n)
    return verdict(name, PASS, f"every one of {count} {plural} has its disposition", entries=count, unaddressed=0)


def product_roots() -> List[str]:
    """The product checkouts the cited-commits check reads: AGENT_WRITE_PATH from the environment, else the
    bound agent's local-paths.conf. It is a ;-separated list (g-321-05)."""
    raw = os.environ.get("AGENT_WRITE_PATH")
    if raw is None:
        agent = os.environ.get("MIND_AGENT", "").strip()
        raw = read_paths_conf(agent_dir(agent) / "local-paths.conf").get("AGENT_WRITE_PATH") if agent else ""
    return [p.strip() for p in (raw or "").split(";") if p.strip()]


def closure_note(goal_id: str, summary_file: Optional[str], run: Runner,
                 summary: Optional[str] = None) -> Tuple[str, Optional[tuple]]:
    """(the closure note, None), or ("", (rc, out, err)) when the record could not be read.

    The note the closure-evidence gate judges (its pick_note): the record's outcome_note, else the --summary text or
    the --summary-file; "" when none holds one yet."""
    rc, out, err = run(bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"), None)
    rows = parse_json(out)
    if rc != 0 or not isinstance(rows, list):
        return "", (rc, out, err)
    live = [r for r in rows if isinstance(r, dict) and r.get("status") != "superseded"]
    note = str(live[0].get("outcome_note") or "") if len(live) == 1 else ""
    if not note.strip() and summary is not None:
        note = summary
    elif not note.strip() and summary_file:
        try:
            note = Path(summary_file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            note = ""
    return note, None


def check_cited_commits(goal_id: str, summary_file: Optional[str], run: Runner, status: str = "completed",
                        evaluate: Optional[Callable] = None, roots: Optional[List[str]] = None,
                        summary: Optional[str] = None) -> dict:
    """A product-repo commit a MET row cites, read where it should have landed ().

    The note is the one the closure-evidence gate judges (its pick_note: the record's outcome_note, else the
    --summary text or file). gates.cited_commit_landing places each cited sha in a product clone on this box, fetches
    that repo's published namespaces and asks its forge. FAIL only when both say no remote ref and no pull
    request holds it; a read that could not settle it is a warning and never a FAIL (a failed fetch stays
    advisory). It writes nothing.
    """
    name = "cited-commits"
    if status != "completed":
        return verdict(name, SKIPPED, f"a {status} close claims no landed work (not evidence)")
    note, failed = closure_note(goal_id, summary_file, run, summary)
    if failed:
        return unreadable(name, *failed, why=", so the cited commits were not read")
    if not note.strip():
        return verdict(name, SKIPPED, "no closure note to read yet (not evidence)")
    clones = cited_commit_landing.product_clones(product_roots() if roots is None else roots)
    r = (evaluate or cited_commit_landing.evaluate)(note, clones=clones, mind_root=str(PROJECT_ROOT))
    counts = {k: len(r[k]) for k in ("on_ref", "flagged", "warn", "not_commit", "unplaced")}
    said = (f"{counts['on_ref']} landed, {counts['flagged']} on no remote ref, {counts['warn']} unsettled, "
            f"{counts['not_commit']} not commits, {counts['unplaced']} not placed, {r['mind']} Mind commits")
    # Not placed is counted, never warned: the closing box holds its own commits, so a token no clone here
    # holds is mostly no commit at all (116 of 547 tokens in the replay over 641 closes).
    warns = [f"warning: OUTCOME {w['row']}: {w['sha']} ({w['repo']}): {w['why']}" for w in r["warn"]]
    if r["flagged"]:
        found = [f"OUTCOME {f['row']}: {f['sha']} in {f['repo']}: {f['why']}, as of {r.get('read_at')}"
                 for f in r["flagged"]]
        fix = "\n".join(dict.fromkeys(f["landing_path"] for f in r["flagged"]))
        return verdict(name, FAIL, f"a cited product-repo commit is on no remote ref ({said})", found + warns,
                       fix, **counts)
    if r["on_ref"]:
        return verdict(name, PASS, f"every cited product-repo commit read is on a remote ref or a pull request "
                       f"({said})", warns, **counts)
    return verdict(name, SKIPPED, f"no cited product-repo commit was settled ({said}; not evidence)", warns,
                   **counts)


PROMISE_FILES = 20              # cited .md files read per note
PROMISE_FILE_BYTES = 2_000_000  # a cited file larger than this is not read
PROMISE_GOAL_IDS = 10           # goal ids looked up per note: each lookup reads both goal stores whole (~0.6 s)
PROMISE_FIX = ("file the goal and put its id in the same sentence as the phrase, or cite the board post (msg-...) "
               "that carries the ask; a worker that may not file relays it (worker-goal-filing.md, case B) and says "
               "relayed beside the phrase. Then re-run this once")


@functools.lru_cache(maxsize=None)
def _script(name: str):
    """A hyphenated script in this directory, imported by its path."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPT_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def promise_reads(said: List[str]) -> dict:
    """The two lookups promise_ids.evaluate takes, reading this world's goal stores (goal-resolve) and its board
    (board-citation-check). A lookup that fails, or a goal id past PROMISE_GOAL_IDS, answers None (not read) and says
    why in said, so it never reads as an id the store lacks."""
    asked: List[str] = []

    def resolve_goal(gid: str) -> Optional[str]:
        if not WORLD_DIR:
            said.append("no world is configured, so no goal id was looked up")
            return None
        if len(asked) >= PROMISE_GOAL_IDS:
            said.append(f"goal ids past the first {PROMISE_GOAL_IDS} were not looked up")
            return None
        asked.append(gid)
        try:
            return _script("goal-resolve").resolve(gid, str(WORLD_DIR)).get("disposition")
        except Exception as e:  # a lookup that could not run is "not read", never "not held"
            said.append(f"goal-resolve did not read {gid} ({type(e).__name__}: {e})")
            return None

    def board_ids() -> Optional[set]:
        try:
            ids = _script("board-citation-check").load_board_ids(Path(WORLD_DIR)) if WORLD_DIR else set()
        except Exception as e:  # as above: an unread board holds no verdict on any id
            said.append(f"the board was not read ({type(e).__name__}: {e})")
            return None
        if not ids:
            said.append("the board read returned no post ids")
        return ids or None

    return {"resolve_goal": resolve_goal, "board_ids": board_ids}


def check_promise_ids(goal_id: str, summary_file: Optional[str], run: Runner, claimed_at: Optional[datetime],
                      unchecked_why: str, evaluate: Optional[Callable] = None,
                      summary: Optional[str] = None) -> dict:
    """A promised follow-up goal or board ask, with the id that carries it ().

    gates.promise_ids reads the closure note (closure_note) and each .md file the note cites that this box holds.
    FAIL only on a promise this unit wrote that cites no id of its kind: one in the note, or in a cited file modified
    at or after this unit's claim. The same promise in a cited file not modified since the claim is a warning, since
    this closer did not write it, and so is a cited id the store does not hold or did not read (an agent-queue goal,
    a peer deployment's post). It runs on a skipped close too: a moot goal can hand its work on. It writes nothing.
    """
    name = "promise-ids"
    note, failed = closure_note(goal_id, summary_file, run, summary)
    if failed:
        return unreadable(name, *failed, why=", so the closure note was not read for promises")
    if not note.strip():
        return verdict(name, SKIPPED, "no closure note to read yet (not evidence)")
    sources, authored, warns, absent = [("the note", note)], {"the note"}, [], 0
    cited = [t for t in closure_evidence.path_tokens(note) if t.lower().endswith(".md")]
    if len(cited) > PROMISE_FILES:
        warns.append(f"warning: {len(cited) - PROMISE_FILES} cited .md file(s) past the first {PROMISE_FILES} "
                     "were not read")
    for tok in cited[:PROMISE_FILES]:
        try:
            p = resolve(tok)
            if not p.is_file():
                absent += 1
                continue
            st = p.stat()
            if st.st_size > PROMISE_FILE_BYTES:
                warns.append(f"warning: {tok} is over {PROMISE_FILE_BYTES} bytes and was not read")
                continue
            sources.append((tok, p.read_text(encoding="utf-8", errors="replace")))
        except Exception as e:  # an unconfigured world/ or meta/, an unreadable file: said, never a crash
            warns.append(f"warning: {tok} was not read ({e})")
            continue
        if claimed_at is not None and (datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).replace(tzinfo=None)
                                       >= claimed_at):
            authored.add(tok)
    said: List[str] = []
    promises = (evaluate or (lambda s: promise_ids.evaluate(s, **promise_reads(said))))(sources)
    live = [p for p in promises if not p["relayed"]]
    need = {"filing": "goal id or board post id", "ask": "board post id (a goal id does not back an ask)"}

    def at(p: dict) -> str:
        return f"{p['source']}, line {p['line']}: \"{p['phrase']}\""

    bare = [p for p in live if not p["ids"] and p["source"] in authored]
    elsewhere = ("modified before this unit's claim" if claimed_at is not None
                 else f"not attributed to this unit, as its claim time was not read ({unchecked_why})")
    warns += [f"warning: {at(p)} cites no {need[p['kind']]}, in a cited file {elsewhere}"
              for p in live if not p["ids"] and p["source"] not in authored]
    for p in live:
        for i, held in p["found"].items():
            if held is False:
                warns.append(f"warning: {at(p)} cites {i}, which is not in this world's "
                             f"{'board' if i.startswith('msg-') else 'goal stores'} (an agent-queue goal or a peer "
                             "deployment's post is not read here)")
            elif held is None:
                warns.append(f"warning: {at(p)} cites {i}, which was not looked up")
    warns += [f"warning: {s}" for s in dict.fromkeys(said)]
    counts = {"promises": len(live), "unbacked": len(bare), "relayed": len(promises) - len(live),
              "sources": len(sources), "cited_absent": absent}
    said_line = (f"{len(live)} promise(s) in {len(sources)} source(s) read, {len(bare)} this unit wrote with no id, "
                 f"{counts['relayed']} relayed" + (f", {absent} cited .md file(s) not on this box" if absent else ""))
    if bare:
        return verdict(name, FAIL, f"a promised follow-up cites no id that carries it ({said_line})",
                       [f"{at(p)} cites no {need[p['kind']]}" for p in bare] + warns, PROMISE_FIX, **counts)
    if any(p["source"] in authored for p in live):
        return verdict(name, PASS, f"each promise this unit wrote cites an id ({said_line})", warns, **counts)
    return verdict(name, SKIPPED, f"no promise this unit wrote to read ({said_line}; not evidence)", warns, **counts)


def resolve(path: str) -> Path:
    """An absolute path as given; world/ and meta/ to their configured dirs, and
    anything else under the project root (the Mind's one path contract)."""
    p = Path(path)
    return p if p.is_absolute() else resolve_file_path(path)


TS = "%Y-%m-%dT%H:%M:%S"  # the checkpoint's selected_at, naive UTC


def claim_time(checkpoint: dict, goal_id: str) -> Tuple[Optional[datetime], str]:
    """(when this unit claimed the goal, "") from the checkpoint, else (None, why not).
    Only a checkpoint anchoring THIS goal speaks for it: the slot is reused across goals."""
    anchor = checkpoint.get("goal_id")
    if anchor != goal_id:
        return None, (f"the checkpoint anchors {anchor}, not {goal_id}" if anchor
                      else "no checkpoint anchors this goal")
    raw = checkpoint.get("selected_at")
    try:
        t = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None, f"the checkpoint's selected_at {raw!r} is not a time"
    return (t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t), ""


def check_artifacts(artifacts: List[str], claimed_at: Optional[datetime], unchecked_why: str) -> dict:
    if not artifacts:
        return verdict("artifact", SKIPPED, "no --artifact given (Q4 needs one)")
    missing, found = [], []
    for a in artifacts:
        try:
            p = resolve(a)
        except Exception as e:  # an unconfigured world/ or meta/ is a finding, not a crash
            missing.append(f"{a}: {e}")
            continue
        if p.is_file():
            found.append(str(p))
        else:  # a directory is refused too, but "no such file" would send the closer looking for it
            missing.append(f"{a}: {'a directory, not a file' if p.is_dir() else 'no such file'} ({p})")
    if missing:
        return verdict("artifact", FAIL, f"{len(missing)} of {len(artifacts)} artifact(s) missing or not a file",
                       missing, "pass the file this goal produced: an absolute path, or one under "
                       "world/, meta/ or the project root", paths=found)
    # Currency answers AGE only (module docstring), so it warns and never refuses.
    warnings, stale = [], []
    if claimed_at is None:
        warnings.append(f"warning: currency not checked ({unchecked_why}), so a file left by an "
                        "earlier run would read the same as this unit's")
    else:
        for f in found:
            try:
                made = datetime.fromtimestamp(Path(f).stat().st_mtime, tz=timezone.utc).replace(tzinfo=None)
            except (OSError, OverflowError, ValueError) as e:
                warnings.append(f"warning: currency not checked for {f} ({e})")
                continue
            if made < claimed_at:
                hours, minutes = divmod(int((claimed_at - made).total_seconds()) // 60, 60)
                stale.append(f)
                warnings.append(f"warning: {f} predates this unit's claim (modified {made.strftime(TS)}, "
                                f"claimed {claimed_at.strftime(TS)}, {hours} h {minutes} min earlier), so it "
                                "reads as left by an earlier run. Pass the file THIS execution produced; if "
                                "citing the earlier file is the point, say so in the close note")
    return verdict("artifact", PASS, f"{len(found)} file(s) exist: {', '.join(found)}"
                   + (f"; {len(stale)} predate this unit's claim" if stale else ""),
                   warnings, paths=found, stale=stale)


def _claimed_file(token: str, claim: str, artifacts: List[str]) -> str:
    """The file a claim names, as a word the shell takes: where the claim's own path leads, else the one --artifact of
    that name, else a blank. (The gate's token has lost the slash an absolute path begins with.)"""
    try:
        p = resolve("/" + token if "/" + token in claim else token)
        found = [str(p)] if p.is_file() else [a for a in artifacts if Path(a).name == token]
    except Exception:  # an unconfigured world/ or meta/, as in check_artifacts
        found = []
    return shlex.quote(found[0]) if len(found) == 1 else f"<path of {token}>"


def check_positive_state(claim: Optional[str], evidence: str, override: Optional[str], run: Runner,
                         artifacts: List[str] = ()) -> dict:
    if not claim:
        return verdict("positive-state", SKIPPED, "no --claim given (not evidence)")
    argv = [sys.executable, str(SCRIPT_DIR / "positive-state-gate.py"), "--claim", claim,
            "--evidence", evidence or ""]
    if override:
        argv += ["--override", override]
    rc, out, err = run(argv, None)
    d = parse_json(out)
    if not isinstance(d, dict) or "would_block" not in d:
        return unreadable("positive-state", rc, out, err)
    if rc == 1 and d["would_block"]:
        # The fix is a call that passes: a Mind that passed the file's own text, as this line once told it to, was
        # refused each time, since that text does not name the file ().
        unread = d.get("paths_unverified") or []
        files = " ".join(_claimed_file(p, claim, artifacts) for p in unread)
        return verdict("positive-state", FAIL, "the claim names a file that your evidence does not name",
                       [f"not in the evidence: {p}" for p in unread],
                       "the evidence has to name each file, and a file's own text does not. For a file that is there: "
                       f"--evidence \"$(ls -l {files})\". For what it says: --evidence \"$(grep -HF -e "
                       f"'<words you read in it>' {files})\". Or leave --claim out: --artifact <file> alone checks "
                       "that the file is there. A false positive: --override-positive-state \"<why>\"",
                       reason=d.get("reason"))
    if rc == 0 and d.get("gate_error"):
        return verdict("positive-state", ERROR, f"not checked: {d['gate_error']}")
    if rc == 0 and not d.get("trigger_matched"):
        return verdict("positive-state", SKIPPED, "the claim binds no file to a state (not evidence)")
    if rc == 0:
        return verdict("positive-state", PASS, d.get("reason") or "verified")
    return unreadable("positive-state", rc, out, err)


def check_q4(goal_id: str, paths: List[str], source_file: Optional[str], run: Runner,
             authored_against: Optional[str] = None) -> dict:
    if not paths:
        return verdict("q4", SKIPPED, "no artifact file to sample (not evidence)")
    argv = bash_cmd(SCRIPT_DIR / "q4-provenance-sample.sh", "--goal", goal_id,
                    *[x for p in paths for x in ("--artifact", p)], "--json",
                    *(["--source-file", source_file] if source_file else []),
                    *(["--authored-against", authored_against] if authored_against else []))
    rc, out, err = run(argv, None)
    d = parse_json(out)
    v = d.get("verdict") if isinstance(d, dict) else None
    if v not in ("pass", "fail", "skipped") or (rc == 1) != (v == "fail"):
        return unreadable("q4", rc, out, err, why=f", verdict {v!r}")
    counts = f"{d.get('sampled_count')}/{d.get('clusters_total')} cluster(s)"
    # A code artifact is sampled on comments and docstrings only (): say so
    # beside the count, or a clean line reads as coverage of code that was never looked at.
    code = d.get("code_scoped") or []
    if code:
        counts += (f"; {len(code)} code artifact(s) sampled on comments and docstrings only "
                   f"({sum(c['kept_lines'] for c in code)} of {sum(c['total_lines'] for c in code)} lines kept)")
    extra = [f"unreadable artifact: {m}" for m in d.get("artifacts_missing") or []]
    if v == "fail":
        found = [f"{f.get('artifact')}: L{f.get('start_line')}-{f.get('end_line')} {f.get('kind')}: {f.get('detail')}"
                 for f in d.get("findings") or []]
        # One remedy per finding kind, because missing- and decorative-citation are
        # fixed in opposite ways (guard-6180) and one shared line produced repeat
        # FAILs (). Only a whole-file Read counts: read_tracker credits no
        # ranged read. A curl fetch IS recorded since , so it is not named.
        return verdict("q4", FAIL, f"sampled {counts}, {len(found)} finding(s)", found + extra,
                       "missing-citation: put a source token (a goal id, guard or rb id, URL, "
                       "board msg id or tree node key) INSIDE the flagged lines, or tag them "
                       "[UNVERIFIED -- <why>]. decorative-citation: Read the cited file whole with "
                       "the Read tool, with no offset or limit, or fetch a cited URL; a ranged Read, "
                       "or cat, sed or head in Bash, never counts, nor does a read from before a "
                       "compaction (it emptied the manifest): Read it again. For a file too big to "
                       "Read whole, a slash-joined word that is not a citation, or a source you never "
                       "opened: tag the line, reword it, or drop it. direction-contradiction: correct "
                       "the claim to what its source says. Text this goal CARRIED rather than wrote "
                       "(a fold, an edit of an untracked file) is not yours to fix: re-run with "
                       "--authored-against <copy of the one artifact from before the edit>. "
                       "No override, by design", verdict=v, counts=counts)
    if v == "skipped":
        return verdict("q4", SKIPPED, f"skipped, NOT a pass: {d.get('skip_reason')}", extra,
                       verdict=v, counts=counts)
    return verdict("q4", PASS, f"sampled {counts}, no finding", extra, verdict=v, counts=counts)


def check_fidelity(goal_id: str, source: str, summary_file: Optional[str], run: Runner,
                   status: str = "completed", summary: Optional[str] = None) -> dict:
    """The close-review entity diff, run at close time (). The review of a
    closure diffs the goal's source entities against the artifact that answers it and
    FAILs when a source entity is missing from the artifact — the founding incident's
    defect, which used to surface two days later at review. This runs that same engine
    on the note this close is about to write, so a closer sees a missing source entity
    immediately instead of at review.

    It CALLS close-review-verdict.source_fidelity (loaded by path, its filename is
    hyphenated) and close-review-inputs.source_text, so there is ONE entity extractor
    and ONE source builder, never a second copy (outcome 3). SKIPPED — not PASS — when
    the inputs cannot be built (no goal record, no artifact text), because a check that
    could not run is not evidence, and for a close that is not completed: close-review
    judges completed closes only, so a moot or blocked note owes no entity list."""
    if status != "completed":
        return verdict("fidelity", SKIPPED, "skipped, NOT a pass: the close-review entity diff judges a completed "
                       f"close, not a {status} one")
    try:
        gate = _gate()
        goal = gate.load_goal(goal_id, source)
        if not goal or not isinstance(goal, dict):
            return verdict("fidelity", SKIPPED,
                           f"skipped, NOT a pass: no live goal record for {goal_id}")
        # A recurring goal's description grows an appended history block every cycle, and each block names that
        # cycle's ids and transcript name prefixes, which the fleet text rule keeps out of a note: no note can name
        # them all (: 32 absent of 32, no override). So a recurring goal is compared on its title, outcomes
        # and checks, the part that stays the same from cycle to cycle ().
        recurring = bool(goal.get("recurring"))
        source_text = _cri().source_text({**goal, "description": ""} if recurring else goal)
        # The artifact is the note this close is about to write: the --summary text or the
        # --summary-file when given (a worker keeps its table there), else the goal record's outcome_note.
        if summary is not None:
            artifact_text = summary
        elif summary_file:
            try:
                artifact_text = Path(summary_file).read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                return verdict("fidelity", SKIPPED,
                               f"skipped, NOT a pass: cannot read --summary-file {summary_file} ({e})")
        else:
            artifact_text = str(goal.get("outcome_note") or "")
            if not artifact_text.strip():
                return verdict("fidelity", SKIPPED,
                               "skipped, NOT a pass: the record has no outcome_note and this run passed "
                               "no --summary-file, so there is no artifact to diff. Write the closure "
                               "narrative to a file (worker-loop Phase 3.9) and re-run with --summary-file "
                               "<that file>")
        closer_sids = [goal.get(f) for f in ("completed_by_sid", "claimed_by_sid") if goal.get(f)]
        fid = _crv().source_fidelity(source_text, artifact_text, goal_id=goal_id,
                                     closer_sids=closer_sids)
        findings = _crv().fidelity_findings(fid)
        counts = (f"{len(fid['source_entities'])} source, {len(fid['artifact_entities'])} artifact "
                  f"entit{'y' if len(fid['source_entities']) == 1 else 'ies'}")
        if fid.get("passed"):
            basis = " (recurring goal: compared with its title, outcomes and checks, not its description)" \
                if recurring else ""
            return verdict("fidelity", PASS, f"every source entity is named in the artifact ({counts}){basis}",
                           findings, counts=counts)
        return verdict("fidelity", FAIL,
                       f"{len(fid['missing'])} source entit"
                       f"{'y' if len(fid['missing']) == 1 else 'ies'} missing from the artifact ({counts})",
                       findings,
                       "add the missing id(s) to the closure note, or the artifact this close names, so "
                       "the note answers every entity the source enumerated. A missing entity is the "
                       "founding incident's defect: the work named under a different identity, or not done "
                       "at all. Re-run this with --summary-file after correcting the note",
                       counts=counts, missing=fid["missing"], invented=fid["invented"])
    except Exception as e:  # a fidelity check that could not run is not a pass, never a crash
        return verdict("fidelity", SKIPPED,
                       f"skipped, NOT a pass: the fidelity engine could not run ({type(e).__name__}: {e})")


def derive_q1(ce: dict, art: dict, ps: dict, fid: dict | None = None) -> dict:
    """Q1's mechanical half: the closure table is its evidence, so Q1 stands when
    the table passed and no artifact or file-state claim failed. The fidelity check
    (g-306-761) is part of that: a missing source entity is the founding incident's
    defect, so a fidelity FAIL fails Q1 too, and the closer sees it at close time."""
    checks = [ce, art, ps] + ([fid] if fid is not None else [])
    failed = [c["check"] for c in checks if c["state"] == FAIL]
    if failed:
        return verdict("q1", FAIL, f"not established: {', '.join(failed)} failed")
    if ce["state"] != PASS:
        return verdict("q1", OPEN, f"the table check {ce['state'].lower()}, so Q1 is yours to judge "
                       "(and to checkpoint)")
    paths = art["data"].get("paths") or []
    return verdict("q1", PASS, "the closure table passed" + (f"; artifact {', '.join(paths)}" if paths else ""),
                   artifact=",".join(paths) or "closure-evidence table")


class Writer:
    """The skill's state writes, through the same wrappers the skill named."""

    def __init__(self, goal_id: str, run: Runner, checkpoint: dict, absent: bool = False):
        self.goal_id, self.run, self.done, self.failed, self.held = goal_id, run, [], [], []
        self.warned: List[str] = []  # stderr of a write that exited 0
        self.absent = absent  # no checkpoint file: the update warns, exits 0 and keeps nothing
        # The checkpoint is ONE slot reused across goals, and iteration-close copies
        # its phase_progress onto whichever goal it anchors. So a key written while it
        # anchors another goal lands on THAT goal's record as its verdict. Absent is
        # different: the update still runs, because its missing-checkpoint warning and
        # ledger row are how a skipped anchor is detected (loop-state-save.cmd_update).
        self.anchor = checkpoint.get("goal_id")

    def _do(self, what: str, argv: List[str], stdin: Optional[str] = None) -> None:
        rc, _out, err = self.run(argv, stdin)
        if rc == 0:
            self.done.append(what)
            if (err or "").strip():
                self.warned.append(f"{what}: {err.strip()[:700]}")  # its head says what happened, then the remedy
        else:
            self.failed.append(f"{what}: rc={rc} {(err or '').strip()[-160:]}")

    def checkpoint(self, **kv) -> None:
        what = "checkpoint " + " ".join(f"{k}={v}" for k, v in kv.items())
        if self.anchor not in (None, self.goal_id):
            self.held.append(f"{what}: the checkpoint anchors {self.anchor}, not {self.goal_id}")
            return
        args = [x for k, v in kv.items() for x in ("--set", f"phase_progress.{k}={v}")]
        self._do(what, bash_cmd(SCRIPT_DIR / "loop-state-save.sh", "update", *args))
        if self.absent and self.done[-1:] == [what]:
            self.held.append(self.done.pop() + ": no iteration checkpoint exists, so the update kept nothing")

    def diary(self, entry_type: str, content: str) -> None:
        row = {"entry_type": entry_type, "goal_id": self.goal_id, "content": content}
        self._do(f"diary {content[:40]!r}", bash_cmd(SCRIPT_DIR / "execution-diary.sh", "append"),
                 json.dumps(row, ensure_ascii=False))

    def gap(self, check: str, detail: str) -> None:
        row = {"type": "verification_gap", "source_goal": self.goal_id,
               "observation": f"verify pre-flight {check} FAIL: {detail}"[:600]}
        self._do(f"sensory_buffer {check} gap", bash_cmd(SCRIPT_DIR / "wm-append.sh", "sensory_buffer"),
                 json.dumps(row, ensure_ascii=False))


def record(results: Dict[str, dict], w: Writer) -> None:
    """The writes each replaced step made, keyed exactly as the skill keys them."""
    c = results["checks"]
    if c["data"].get("total"):
        n = f"{c['data']['passed']}/{c['data']['total']}"
        w.checkpoint(standard_checks_passed=n)
        w.diary("finding", f"Verify: {n} standard checks passed")
    q1 = results["q1"]
    if q1["state"] == PASS:
        w.checkpoint(q1_passed="true", q1_artifact=q1["data"]["artifact"])
        w.diary("finding", f"Q1 passed: artifact={q1['data']['artifact']}")
        for p in results["artifact"]["data"].get("stale") or []:
            w.diary("finding", f"Q1 artifact predates this unit's claim: {p}")
    ps = results["positive-state"]
    if ps["state"] == FAIL:
        w.gap("positive-state", ps["data"].get("reason") or "; ".join(ps["findings"]))
    q4 = results["q4"]
    if q4["data"].get("verdict"):
        v = q4["data"]["verdict"]
        # Both keys: the bool cannot say "skipped", and a reader must never see a
        # skip as a pass (worker-closure-audit.q4_state_of).
        w.checkpoint(q4_passed="true" if v == "pass" else "false", q4_verdict=v)
        w.diary("finding", f"Q4 provenance: {v}, {q4['data']['counts']}")
        if v == "fail":
            for f in q4["findings"]:
                w.gap("q4", f)


def _no_checkpoint(rc: int, out: Optional[str]) -> bool:
    """loop-state-save.sh read exits 1 and prints null when there is no checkpoint file."""
    return rc == 1 and (out or "").strip() == "null"


Q3_SCOPES = ("unit", "integration")


def record_answers(goal_id: str, source: str, q2: Optional[str] = None, q3: Optional[str] = None,
                   run: Runner = run_script) -> dict:
    """Record mode (--record-q2 / --record-q3): the writes the skill's On Q2 PASS and On Q3 assessed steps made by
    hand, the same keys, rows and order through the same wrappers. It runs no check, so it prints no verdict.

    The hand step wrote onto whichever goal the checkpoint anchored, and that goal's own verify then skipped its Q2
    and Q3 on these answers. So such a checkpoint is left alone, as the pre-flight leaves it; that, and a missing one,
    is a "not written" line. A failed write is rc 4 and its own WRITE FAILED line, never a clean line."""
    rc, out, _err = run(bash_cmd(SCRIPT_DIR / "loop-state-save.sh", "read"), None)
    cp = parse_json(out) if rc == 0 else None
    absent, notes = _no_checkpoint(rc, out), []
    if not isinstance(cp, dict):
        cp = {}
        if not absent:
            notes.append(f"the checkpoint could not be read (rc={rc}), so its anchor was not checked")
    w = Writer(goal_id, run, cp, absent)
    if q2 is not None:
        w.checkpoint(q2_passed="true", q2_failure_mode_checked=q2)
        w.diary("finding", f"Q2 passed: failure-mode={q2}")
    if q3 is not None:
        w.checkpoint(q3_scope=q3)
        w.diary("observation", f"Q3 scope: {q3}")
    return {"goal_id": goal_id, "source": source, "mode": "record", "wrote": w.done,
            "write_failures": w.failed, "not_written": w.held, "notes": notes + w.warned,
            "rc": RC_ERROR if w.failed else 0}


def render_record(r: dict) -> str:
    made, bad, held = len(r["wrote"]), len(r["write_failures"]), len(r["not_written"])
    n = made + bad + held
    head = (f"WRITE FAILED: {bad} of {n} write(s) not made; make each again" if bad
            else f"{made} of {n} write(s) made" if held
            else f"{n} write(s) made") + "; record mode runs no check, so this is no verdict"
    lines = [f"VERIFY RECORD {r['goal_id']} ({r['source']}): {head}",
             "  wrote: " + ("; ".join(r["wrote"]) or "nothing")]
    lines += [f"  WRITE FAILED: {f}" for f in r["write_failures"]]
    lines += [f"  not written: {f}" for f in r["not_written"]]
    lines += [f"  note: {x}" for x in r["notes"]]
    return "\n".join(lines)


def preflight(goal_id: str, source: str, artifacts: List[str], *, source_file=None, claim=None,
              evidence="", override_ps=None, summary_file=None, write=True,
              authored_against=None, status="completed", run: Runner = run_script,
              cited_evaluate: Optional[Callable] = None, cited_roots: Optional[List[str]] = None,
              promise_evaluate: Optional[Callable] = None, summary: Optional[str] = None) -> dict:
    results: Dict[str, dict] = {}
    results["checks"] = check_structured(goal_id, run)
    results["closure-evidence"] = check_closure_evidence(goal_id, source, summary_file, run, status, summary)
    results["deferred-outcomes"] = check_deferred_outcomes(goal_id, source, run, status)
    results["cited-commits"] = check_cited_commits(goal_id, summary_file, run, status, cited_evaluate, cited_roots,
                                                   summary)
    # One read of the checkpoint serves the claim time (promise-ids, artifact) and the Writer's anchor.
    rc, out, _err = run(bash_cmd(SCRIPT_DIR / "loop-state-save.sh", "read"), None)
    cp = parse_json(out) if rc == 0 else None
    checkpoint, absent = cp if isinstance(cp, dict) else {}, _no_checkpoint(rc, out)
    claimed = claim_time(checkpoint, goal_id)
    results["promise-ids"] = check_promise_ids(goal_id, summary_file, run, *claimed, promise_evaluate, summary)
    results["artifact"] = check_artifacts(artifacts, *claimed)
    results["positive-state"] = check_positive_state(claim, evidence, override_ps, run,
                                                     results["artifact"]["data"].get("paths") or [])
    results["q4"] = check_q4(goal_id, results["artifact"]["data"].get("paths") or [], source_file, run,
                             authored_against)
    results["fidelity"] = check_fidelity(goal_id, source, summary_file, run, status, summary)
    results["q1"] = derive_q1(results["closure-evidence"], results["artifact"], results["positive-state"],
                              results["fidelity"])
    wrote, failures, held = [], [], ["every write (--no-write)"]
    if write:
        w = Writer(goal_id, run, checkpoint, absent)
        record(results, w)
        wrote, failures, held = w.done, w.failed, w.held
    states = [r["state"] for r in results.values()]
    overall = FAIL if FAIL in states else ERROR if ERROR in states else PASS
    return {"goal_id": goal_id, "source": source, "verdict": overall, "results": results,
            "wrote": wrote, "write_failures": failures, "not_written": held, "summary_file": summary_file,
            "summary": summary,
            "rc": RC_FAIL if overall == FAIL else RC_ERROR if overall == ERROR else 0}


def render(r: dict) -> str:
    n = sum(len(x["findings"]) for x in r["results"].values() if x["state"] in (FAIL, ERROR))
    head = {PASS: "PASS", FAIL: f"FAIL: fix every finding below, then re-run this once ({n} finding(s))",
            ERROR: "INCOMPLETE: a check could not run, and that is not a pass"}[r["verdict"]]
    lines = [f"VERIFY PRE-FLIGHT {r['goal_id']} ({r['source']}): {head}"]
    for x in r["results"].values():
        lines.append(f"  {x['check']:<17} {x['state']:<8} {x['summary']}")
        lines += [f"      - {f}" for f in x["findings"][:12]]
        if len(x["findings"]) > 12:
            lines.append(f"      ... and {len(x['findings']) - 12} more")
        if x["remedy"] and x["state"] in (FAIL, ERROR):
            lines.append(f"      fix: {x['remedy']}")
    lines.append("  wrote: " + ("; ".join(r["wrote"]) or "nothing"))
    lines += [f"  WRITE FAILED: {f}" for f in r["write_failures"]]
    lines += [f"  not written: {f}" for f in r["not_written"]]
    lines.append("  still yours: Q1.5 checklist, Q2 negative check, Q3 scope"
                 + (", Q1" if r["results"]["q1"]["state"] == OPEN else "")
                 + ", then the status judgement")
    if r["verdict"] == PASS:
        # The table check's own line on a recurring goal says "never status=completed"; that is the RECORD's status.
        # The close below still takes --status completed and routes it through complete-by (iteration-close do_verify).
        recurring = str(r["results"]["closure-evidence"].get("summary") or "").startswith(
            "did not apply: recurring goal")
        if recurring and os.environ.get("BODY_ROLE", "").strip().lower() != "worker":
            # A reducer closes a recurring goal with recurring-close.sh: iteration-close --phase verify alone is the
            # guard-1591 anti-pattern (substantive_runs, substantive_hits and consecutive_deep do not advance).
            # recurring-close.sh takes the evidence rows through --summary and has no --narrative-file ().
            lines.append(f"  next, after that judgement: bash core/scripts/recurring-close.sh {r['goal_id']} "
                         f"<routine|deep> --source {r['source']} --summary \"<the OUTCOME rows>\" "
                         "(recurring goal, reducer: never iteration-close --phase verify directly, guard-1591)")
        else:
            lines.append(f"  next, after that judgement: bash core/scripts/iteration-close.sh --phase verify "
                         f"--goal {r['goal_id']} --status <completed|blocked|skipped> --source {r['source']} "
                         "--outcome <deep|routine> "
                         + ("--summary \"<the text you passed here>\"" if r.get("summary") else
                            "--summary \"<one line: what this unit did>\" "
                            f"--narrative-file {r.get('summary_file') or '<your Phase 3.9 narrative file>'}")
                         + (" (recurring goal: this close routes --status completed through complete-by, and the "
                            "record stays pending)" if recurring else ""))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("--artifact", action="append", default=[],
                    help="a file this goal produced (repeatable): Q1 checks it exists and warns if it "
                         "predates this unit's claim, Q4 samples it")
    ap.add_argument("--source-file", default=None, help="Q4: the source the artifact must be faithful to")
    ap.add_argument("--authored-against", default=None, metavar="BASELINE",
                    help="Q4, for a fold or an edit of a file git does not track: a copy of the ONE "
                         "--artifact as it stood before this goal wrote to it. Text BASELINE already "
                         "holds is carried, not authored, and is not graded")
    ap.add_argument("--claim", default=None, help="Q1: a file-state claim for the positive-state gate")
    ap.add_argument("--evidence", default="",
                    help="in-turn output that names the claimed file: ls -l or grep -H, not the file's own text alone")
    ap.add_argument("--override-positive-state", default=None, help="justification for a false positive")
    note = ap.add_mutually_exclusive_group()
    note.add_argument("--summary-file", default=None,
                      help="the closure note, when the goal record does not hold one yet")
    note.add_argument("--summary", default=None,
                      help="that note as text, as iteration-close.sh and recurring-close.sh take it")
    ap.add_argument("--status", default="completed", choices=("completed", "skipped", "blocked"),
                    help="the status the close will write. skipped, for a moot goal, passes it to the closure-evidence "
                         "gate, whose skipped close runs only the open-goal check and owes no evidence table. blocked "
                         "runs no closure-evidence gate, as iteration-close.sh runs none. Either skips the "
                         "completed-only checks")
    ap.add_argument("--no-write", action="store_true",
                    help="run and report only: for a reader, a reviewer, or a goal you are not closing")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    ap.add_argument("--record-q2", default=None, metavar="FAILURE_MODE",
                    help="record mode: Q2 passed, naming the failure mode checked. Runs no check")
    ap.add_argument("--record-q3", default=None, choices=Q3_SCOPES, help="record mode: Q3's scope. Runs no check")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return RC_USAGE if e.code else 0
    if args.record_q2 is not None or args.record_q3 is not None:
        checks_only = [f for f, v in (("--artifact", args.artifact), ("--source-file", args.source_file),
                                      ("--authored-against", args.authored_against), ("--claim", args.claim),
                                      ("--evidence", args.evidence),
                                      ("--override-positive-state", args.override_positive_state),
                                      ("--summary-file", args.summary_file),
                                      ("--summary", args.summary is not None), ("--no-write", args.no_write),
                                      ("--status", args.status != "completed")) if v]
        if checks_only or (args.record_q2 is not None and not args.record_q2.strip()):
            print("verify-preflight: --record-q2/--record-q3 run no check and take only --goal, --source and --json"
                  + (f" (not {', '.join(checks_only)})" if checks_only else "; --record-q2 names the failure mode")
                  + ". Nothing was written.", file=sys.stderr)
            return RC_USAGE
        r = record_answers(args.goal, args.source, args.record_q2, args.record_q3, run=run_script)
        print(json.dumps(r, ensure_ascii=False, indent=2) if args.json else render_record(r))
        return r["rc"]
    if args.evidence and not args.claim:
        print("verify-preflight: --evidence backs a --claim; pass both", file=sys.stderr)
        return RC_USAGE
    if worker_without_file(args.summary_file, not args.no_write):
        print(WORKER_NEEDS_FILE, file=sys.stderr)
        return RC_USAGE
    r = preflight(args.goal, args.source, args.artifact, source_file=args.source_file,
                  claim=args.claim, evidence=args.evidence,
                  override_ps=args.override_positive_state, summary_file=args.summary_file,
                  write=not args.no_write, authored_against=args.authored_against, status=args.status,
                  summary=args.summary)
    print(json.dumps(r, ensure_ascii=False, indent=2) if args.json else render(r))
    return r["rc"]


if __name__ == "__main__":
    raise SystemExit(main())
