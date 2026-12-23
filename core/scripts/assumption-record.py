#!/usr/bin/env python3
"""assumption-record: land the sq-016 first-principles spark's two writes for one assumption.

The sq-016 handler (core/config/spark-handlers/sq-016.md) had the model type, for every
INHERITED or UNTESTED assumption it surfaced, a reasoning-bank record with eight fixed fields
and a content template, pipe it to reasoning-bank-add.sh, and, when the assumption was UNTESTED
and the goal succeeded, type a micro-hypothesis JSON with four fixed fields and three templates,
pipe it to wm-append.sh micro_hypotheses, and then decide from memory whether either write had
happened. This script builds both bodies from flags, runs them through the same two wrappers
with the same fields, reads each write back, and says whether the spark fired.

What stays with the model: surfacing and classifying the assumptions, the reasoning-bank check
(retrieve.sh) and whether an existing entry covers the assumption (--covered-by), and the words
of the assumption, the condition, the ground-truth check and the when-to-use conditions.

Usage
  assumption-record.sh --goal <goal-id> --category <cat> --kind inherited|untested
                       --outcome succeeded|failed --assumption "<one line>"
                       --when-to-use "<conditions>" --ground-truth "<what would verify it>"
                       [--condition "<when it may fail>"] [--covered-by rb-NNN]
                       [--no-micro-hyp] [--dry-run]

  --when-to-use and --ground-truth are needed when the reasoning-bank entry is written (no
  --covered-by). --condition is needed when the micro-hypothesis is written: --kind untested
  with --outcome succeeded (success reinforces an unchecked assumption). --no-micro-hyp files
  none there: a micro-hypothesis whose condition cannot be named concretely is noise.

Writes, in order, each through its wrapper:
  rb         reasoning-bank-add.sh, unless --covered-by names the entry that covers it. The id
             is read from the wrapper's reply and read back with reasoning-bank-read.sh --id.
  micro_hyp  wm-append.sh micro_hypotheses, only for untested + succeeded without
             --no-micro-hyp. Read back with wm-read.sh micro_hypotheses --json (the entry
             with this claim and source_goal).
  The second write is attempted when the first is refused: they are independent steps.
  Nothing is retried, so an unconfirmed write is never sent twice.

Report (one JSON object on stdout)
  rb         the new id | "skipped (covered by rb-N)" | "refused" | "unknown"
  micro_hyp  "ok" | "skipped (<why>)" | "refused" | "unknown"
  fired      true when a write was read back; false when no write was sent; otherwise
             "unknown" (a write went out and none could be confirmed)
  refusals   each refused write with the wrapper's exit code and its stderr, word for word
  unconfirmed  each write that got no reply, or whose reply or read-back could not confirm it
  next       what to do about a refusal or an unconfirmed write without filing the other twice
  Each wrapper's stderr (advisories, the wm-append placement and eviction lines) is also
  copied to this script's stderr unchanged.

Exit codes
  0  every write that was due was confirmed (or none was due)
  2  refused before any call; every gap is named
  3  a wrapper refused a write (its exit code and stderr are in the report)
  4  a write could not be confirmed, a wrapper that got no reply included: it may still land
     (takes precedence over 3). Do not run the same call again: read the store first
     (reasoning-bank-read.sh --id, wm-read.sh micro_hypotheses)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

from _runtime_bash import bash_cmd  # noqa: E402

KINDS = ("inherited", "untested")
OUTCOMES = ("succeeded", "failed")
RB_ID = re.compile(r"^rb-\d+$")
COVERED = re.compile(r"^rb-\d+(@[A-Za-z0-9_.-]+)?$")
SLOT = "micro_hypotheses"

RC_OK, RC_REFUSED, RC_WRITE_REFUSED, RC_UNCONFIRMED = 0, 2, 3, 4
NO_REPLY = "WRITE OUTCOME UNKNOWN"  # _runtime.sh _rt_write_unknown: no reply, it may still land
TIMEOUT_S = 180  # as work-discovery-file.py; the wrapper's own send gives up after 90 s


def run_wrapper(script, args, stdin=None):
    """(rc, stdout, stderr) of core/scripts/<script> run with bash from PROJECT_ROOT."""
    try:
        res = subprocess.run(bash_cmd(HERE / script, *args), cwd=str(PROJECT_ROOT),
                             input=(stdin or "").encode("utf-8"), capture_output=True,
                             timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 124, "", f"{NO_REPLY}: {script} did not answer within {TIMEOUT_S}s\n"
    return (res.returncode, res.stdout.decode("utf-8", "replace"),
            res.stderr.decode("utf-8", "replace"))


def _given(value):
    return isinstance(value, str) and value.strip() != ""


def build(args):
    """(plan, errors). plan holds the rb record (or None) and the micro-hypothesis (or None)."""
    errors = []
    for flag in ("goal", "category", "kind", "outcome", "assumption"):
        if not _given(getattr(args, flag)):
            errors.append(f"--{flag.replace('_', '-')}: required")
    if _given(args.kind) and args.kind not in KINDS:
        errors.append(f"--kind: {args.kind!r} is not one of {', '.join(KINDS)}"
                      " (a VERIFIED assumption is not recorded)")
    if _given(args.outcome) and args.outcome not in OUTCOMES:
        errors.append(f"--outcome: {args.outcome!r} is not one of {', '.join(OUTCOMES)}")
    covered = args.covered_by
    if covered is not None and not COVERED.match(covered.strip()):
        errors.append(f"--covered-by: {covered!r} is not a reasoning-bank id (rb-NNN)")
    if covered is None:
        for flag in ("when_to_use", "ground_truth"):
            if not _given(getattr(args, flag)):
                errors.append(f"--{flag.replace('_', '-')}: required for the reasoning-bank "
                              "entry (or give --covered-by rb-NNN when one already covers it)")
    wants_micro = args.kind == "untested" and args.outcome == "succeeded" and not args.no_micro_hyp
    if wants_micro and not _given(args.condition):
        errors.append("--condition: required for an untested assumption on a goal that "
                      "succeeded (the micro-hypothesis names when it may fail), or pass "
                      "--no-micro-hyp when no concrete condition can be named")
    if errors:
        return None, errors

    goal, cat, assumption = args.goal.strip(), args.category.strip(), args.assumption.strip()
    rb = None
    if covered is None:
        did = "did" if args.outcome == "succeeded" else "did not"
        rb = {
            "title": f"Assumption: {assumption}",
            "type": "failure",
            "category": cat,
            "content": (f"Goal {goal} used this assumption without verification: {assumption}. "
                        f"The approach {did} succeed, but the assumption remains unverified. "
                        f"Ground truth check: {args.ground_truth.strip()}."),
            # Surfaced assumptions are methodological: they apply across domains.
            "applies_to": "any",
            "when_to_use": args.when_to_use.strip(),
            "source_goal": goal,
            #  / rb-876 attribution gap: first-principles spark RBs are micro-horizon
            # originated; the stamp keeps the origin traceable. reasoning-bank-add.sh forwards
            # the full JSON and the store keeps extra fields, so no contract change is needed.
            "source_horizon": "micro",
            "tags": ["first-principles", "inherited-assumption"],
        }
    micro = None
    if wants_micro:
        condition = args.condition.strip()
        claim = (f"Goal {goal} succeeded despite untested assumption: {assumption}. "
                 f"This assumption may fail when {condition}.")
        # resolves_when + consumer are REQUIRED (, audit ): a micro-hyp
        # that names no later settling signal and no consumer never settles and is never used.
        resolves_when = (f"next {cat} goal that relies on {assumption}: observe whether it "
                         f"fails under {condition}")
        consumer = f"reasoning-bank entry under {cat} gating future reliance on {assumption} if it fails"
        micro = {"claim": claim, "confidence": 0.40, "source_goal": goal, "source_step": "sq-016", "horizon": "session", "resolves_when": resolves_when, "consumer": consumer}  # noqa: E501
        bad = sorted({k for k, v in micro.items() if isinstance(v, str) and not v.isascii()})
        if bad:
            return None, [f"micro-hypothesis: {', '.join(bad)} holds non-ASCII text; keep it "
                          "ASCII (it is piped to wm-append.sh): reword --assumption, "
                          "--condition, --category or --goal"]
    return {"goal": goal, "assumption": assumption, "condition": (args.condition or "").strip(),
            "rb": rb, "micro": micro, "covered_by": covered and covered.strip(),
            "no_micro": args.no_micro_hyp}, []


def _relay(err):
    """Copy a wrapper's stderr to ours unchanged (advisories, placement, refusals)."""
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")


def _confirm_rb(runner, out, title):
    """(id, None) when the reply names an id that reads back with this title, else (None, why)."""
    try:
        rid = json.loads(out).get("id")
    except (ValueError, AttributeError):
        return None, "reasoning-bank-add.sh exited 0 but its reply is not a JSON record"
    if not isinstance(rid, str) or not RB_ID.match(rid):
        return None, f"reasoning-bank-add.sh exited 0 but its reply has no rb id (id={rid!r})"
    rc, rout, rerr = runner("reasoning-bank-read.sh", ["--id", rid], None)
    if rc != 0:
        return None, (f"{rid}: reasoning-bank-read.sh --id exited {rc}: {rerr.strip()}"
                      if rerr.strip() else f"{rid}: reasoning-bank-read.sh --id exited {rc}")
    try:
        rec = json.loads(rout)
    except ValueError:
        return None, f"{rid}: reasoning-bank-read.sh --id exited 0 but did not print JSON"
    if not isinstance(rec, dict) or rec.get("id") != rid or rec.get("title") != title:
        return None, f"{rid}: the record read back is not the one sent (title differs)"
    return rid, None


def _confirm_micro(runner, micro):
    """None when wm-read.sh shows the entry with this claim and source_goal, else why not."""
    rc, out, err = runner("wm-read.sh", [SLOT, "--json"], None)
    if rc != 0:
        return (f"wm-read.sh {SLOT} --json exited {rc}: {err.strip()}" if err.strip()
                else f"wm-read.sh {SLOT} --json exited {rc}")
    try:
        items = json.loads(out)
    except ValueError:
        return f"wm-read.sh {SLOT} --json did not print JSON"
    if not isinstance(items, list):
        return f"wm-read.sh {SLOT} --json printed {type(items).__name__}, not a list"
    for item in items:
        if (isinstance(item, dict) and item.get("claim") == micro["claim"]
                and item.get("source_goal") == micro["source_goal"]):
            return None
    return f"the appended entry is not in {SLOT} ({len(items)} entries read back)"


def execute(plan, runner=run_wrapper):
    """Land the plan's writes. Returns (rc, report)."""
    report = {"goal": plan["goal"]}
    refusals, unconfirmed, log = [], [], []
    sent = confirmed = 0

    rb = plan["rb"]
    if rb is None:
        report["rb"] = f"skipped (covered by {plan['covered_by']})"
    else:
        sent += 1
        rc, out, err = runner("reasoning-bank-add.sh", [], json.dumps(rb, ensure_ascii=False))
        _relay(err)
        if rc != 0 and NO_REPLY in err:
            report["rb"] = "unknown"
            unconfirmed.append({"write": "rb", "detail": "reasoning-bank-add.sh got no reply"})
        elif rc != 0:
            report["rb"] = "refused"
            refusals.append({"write": "rb", "script": "reasoning-bank-add.sh", "rc": rc,
                             "stderr": err, "stdout": out})
        else:
            rid, why = _confirm_rb(runner, out, rb["title"])
            if rid is None:
                report["rb"] = "unknown"
                unconfirmed.append({"write": "rb", "detail": why})
            else:
                report["rb"] = rid
                confirmed += 1
                log.append(f"FIRST PRINCIPLES: Surfaced inherited assumption from "
                           f"{plan['goal']}: {plan['assumption']}")

    micro = plan["micro"]
    if micro is None:
        report["micro_hyp"] = ("skipped (--no-micro-hyp)" if plan["no_micro"] else
                               "skipped (only an untested assumption on a goal that succeeded)")
    else:
        sent += 1
        rc, out, err = runner("wm-append.sh", [SLOT], json.dumps(micro))
        _relay(err)
        if rc != 0 and NO_REPLY in err:
            report["micro_hyp"] = "unknown"
            unconfirmed.append({"write": "micro_hyp", "detail": "wm-append.sh got no reply"})
        elif rc != 0:
            report["micro_hyp"] = "refused"
            refusals.append({"write": "micro_hyp", "script": "wm-append.sh", "rc": rc,
                             "stderr": err, "stdout": out})
        else:
            why = _confirm_micro(runner, micro)
            if why:
                report["micro_hyp"] = "unknown"
                unconfirmed.append({"write": "micro_hyp", "detail": why})
            else:
                report["micro_hyp"] = "ok"
                confirmed += 1
                log.append(f"FIRST PRINCIPLES -> HYPOTHESIS: untested assumption "
                           f"'{plan['assumption']}' may fail under {plan['condition']}")

    report["fired"] = True if confirmed else (False if sent == 0 else "unknown")
    if refusals:
        report["refusals"] = refusals
    if unconfirmed:
        report["unconfirmed"] = unconfirmed
        report["next"] = ("do not run this call again: read the store first "
                          "(reasoning-bank-read.sh --id, wm-read.sh micro_hypotheses)")
    elif refusals:
        landed = []  # the flags that keep a second run from repeating the write that landed
        if RB_ID.match(report["rb"]):
            landed.append(f"--covered-by {report['rb']}")
        if report["micro_hyp"] == "ok":
            landed.append("--no-micro-hyp")
        report["next"] = "act on the wrapper's words, then run the call again" + (
            f" with {' '.join(landed)}: the other write already landed" if landed else "")
    if log:
        report["log"] = log
    if unconfirmed:
        return RC_UNCONFIRMED, report
    if refusals:
        return RC_WRITE_REFUSED, report
    return RC_OK, report


def parse_args(argv):
    p = argparse.ArgumentParser(prog="assumption-record.sh", description=(
        "Record one INHERITED or UNTESTED assumption for the sq-016 spark: the reasoning-bank "
        "entry, and for an untested assumption on a goal that succeeded, the micro-hypothesis. "
        "Exit 0 confirmed, 2 refused (nothing written), 3 a wrapper refused, 4 unconfirmed."))
    p.add_argument("--goal", help="the goal the assumption was surfaced from")
    p.add_argument("--category", help="the goal's category")
    p.add_argument("--kind", help="inherited | untested")
    p.add_argument("--outcome", help="succeeded | failed (the goal's)")
    p.add_argument("--assumption", help="the assumption, one line")
    p.add_argument("--when-to-use", help="conditions where the assumption is relevant")
    p.add_argument("--ground-truth", help="what would need to be true for it to be verified")
    p.add_argument("--condition", help="when the assumption may fail (untested + succeeded)")
    p.add_argument("--covered-by", help="the rb id that already covers it: no new entry")
    p.add_argument("--no-micro-hyp", action="store_true",
                   help="untested + succeeded, but no concrete condition can be named: the "
                        "micro-hypothesis would be noise (g-303-34), so file none")
    p.add_argument("--dry-run", action="store_true", help="print both bodies; call nothing")
    return p.parse_args(argv)


def main(argv=None, runner=run_wrapper):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    plan, errors = build(args)
    if errors:
        print(json.dumps({"result": "refused", "errors": errors}, indent=2, ensure_ascii=False))
        return RC_REFUSED
    if args.dry_run:
        print(json.dumps({"result": "dry-run", "goal": plan["goal"], "rb": plan["rb"],
                          "covered_by": plan["covered_by"], "micro_hyp": plan["micro"]},
                         indent=2, ensure_ascii=False))
        return RC_OK
    rc, report = execute(plan, runner)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
