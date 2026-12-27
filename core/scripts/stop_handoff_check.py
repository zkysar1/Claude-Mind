#!/usr/bin/env python3
"""stop-handoff-check — graceful-stop D7 refuses the mode flip until THIS stop
has written the continuation handoff (g-373-128), and writes it from one sentence.

WHY. Measured on a live vessel run (g-373-94; instance terminated after the
run): the FAST consolidation path's only writer of
agents/<agent>/session/handoff.yaml is "Step 9: Continuation Handoff" in
core/config/consolidation-housekeeping.md. The mind Read that digest with a
200-line limit, and Step 9 sits past line 200, so it was never read and never
run. D7 then flipped agent-mode and printed a fixed "... and handoff saved"
line anyway. 3/3 vessel graceful endings had no handoff.yaml.
session-summary.yaml DID land every time, because D6.5 writes it by SCRIPT.
That is the rule this check applies (guard-399): a step a model may skip is
guarded by a script on the path it cannot skip. D7 is that path — the stop is
not finished until the mode flips, and the vessel sidecar ends the run seconds
after it does. So this check runs FIRST in D7's command, chained with `&&`
ahead of session-mode-set.sh.

ONE COMMAND WRITES IT. `--next "<words>"` writes the handoff from the Mind's own
words. A refusal used to print all of Step 9: a goal-selector run and some 25
blanks to fill by hand. Measured in a judged run (g-391-398, a model that follows
every list to its end): the Mind reached this check without a handoff, got that
refusal, said that it could not write files, twelve seconds after it had written
some, and ended its stop with none. So D4.1 carries `--next`, and a refusal prints
that one command with one blank. A handoff that the Mind wrote itself (Step 9, the
long form) is never touched. The words it kept are printed back, because the shell
reads the sentence first: between double quotes it runs `this` and fills in $5.

NO STOP ENDS WITH NOTHING. Before it refuses, the check writes what it knows by
itself: the session number, the count of finished goals where working memory still
has it, and that no words were left. That handoff says so in its next_focus, it is
marked (`session_summary.written_by`, and `wordless_at` for the step that asked), it
never reads "Handoff saved", and each step refuses it once: a Mind that was asked at
D4.1 and at D7 and gives no words still gets out. What the replaced file said is
quoted in it: an unreadable handoff of this same stop, whose words broke the YAML, or an
earlier session's that is still here, because /boot deletes the one that it has read.

WHAT "THIS STOP" MEANS. handoff.yaml must be newer than the start of the
current stop. Two markers, and when both exist the LATER one is the reference:
  1. stop-checkpoint.json `stop_started_at` — the GS-0 stamp. The field, not
     the file mtime: GS-0 re-writes the checkpoint on --resume but preserves
     `stop_started_at`, so a handoff written before an interruption still
     counts after the resume.
  2. stop-target-mode's mtime — every stop requester writes it before it sets
     stop-requested, and D7 deletes it only AFTER this check. Needed because
     the measured vessel run skipped GS-0's checkpoint write entirely.
  3. neither exists -> "unverifiable": refused, with a remedy that can be
     satisfied (re-stamp, write, re-run). Passing it would let a handoff left
     by an EARLIER session back the "handoff saved" claim.
Why the later one (g-373-141): each marker is a lower bound on when this stop
began, but write_checkpoint also preserves `stop_started_at` from a checkpoint
that an EARLIER stop left behind without signing off (it never reached the
clear: D7.1 before g-373-140, D7's mode-flip call since). Trusting the checkpoint
first then passed a 50-minute-old handoff from the previous stop. The fresh
stop-target-mode is newer and wins. On a genuine --resume, stop-target-mode
was written before GS-0, so the checkpoint stamp still wins.

TWO CALL SITES. D4.1 runs this check with `--step D4.1`, right after D4
writes the handoff. D7.0 runs it again as the gate on the mode flip. D4.1 is
there because a handoff first written at a D7.0 refusal comes after D6.62's
commit and D6.7's own-cloud flush. The periodic sweep skips an agent dir once
its claim is no longer RUNNING, so on own-cloud that handoff stayed local-only
(g-373-141). `--step` changes the refusal wording and the telemetry caller, and it
is the step that a handoff without words is marked with.
The handoff is dated by its file mtime, never by its embedded `timestamp`:
the model writes that field by hand on the fast path, and a wrong clock in it
would refuse a real handoff. An mtime cannot be typed.

A handoff that is empty or not a YAML mapping does not count: `touch` is not a
handoff.

EXITS. 0 = pass (a fresh handoff exists), or override, or fail-open (the
agent could not be resolved, or the check itself crashed — the mode flip is
chained behind this rc, and a plumbing fault must not strand a stop).
1 = refused, with the one command that passes.
`--proceed-without-handoff "<why>"` is the escape hatch: it prints the reason,
puts it into the handoff without words, logs it to gate telemetry
(decision=override) and exits 0. Every decision is logged under gate id
`stop-handoff-check` (core/config/gates.yaml).

Only a handoff with the Mind's words is called "Handoff saved". D7's fixed text
no longer claims it, so the claim can only appear when this check has passed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

GATE_ID = "stop-handoff-check"
HANDOFF_NAME = "handoff.yaml"
CHECKPOINT_NAME = "stop-checkpoint.json"
TARGET_MODE_NAME = "stop-target-mode"
DIGEST = SCRIPT_DIR.parent / "config" / "consolidation-housekeeping.md"
# The blank that graceful-stop D4.1 and every refusal print after --next. Left as it
# is, it counts as no words.
NEXT_BLANK = "<what this session learned and settled, and what the next one does first>"
NO_WORDS = "Resume the loop. The last session left no words for this one."
QUOTED_MAX = 1500  # characters of the replaced handoff that are quoted


def _iso(epoch: float) -> str:
    # Local naive wall time: the same clock stop_checkpoint._now_iso() writes.
    return dt.datetime.fromtimestamp(epoch).replace(microsecond=0).isoformat()


def resolve_reference(session_dir: Path) -> Optional[Dict[str, Any]]:
    """When did THIS stop begin? The later of the two markers (see the module
    docstring); None when nothing marks it."""
    marks = []
    cp = session_dir / CHECKPOINT_NAME
    try:
        started = json.loads(cp.read_text(encoding="utf-8")).get("stop_started_at")
        if started:
            marks.append(("stop-checkpoint",
                          dt.datetime.fromisoformat(str(started)).timestamp()))
    except (OSError, ValueError, AttributeError, TypeError):
        pass  # absent or unreadable checkpoint -> the other marker alone
    try:
        marks.append(("stop-target-mode", (session_dir / TARGET_MODE_NAME).stat().st_mtime))
    except OSError:
        pass
    if not marks:
        return None
    kind, epoch = max(marks, key=lambda m: m[1])
    return {"kind": kind, "epoch": epoch, "iso": _iso(epoch)}


def inspect_handoff(session_dir: Path) -> Optional[Dict[str, Any]]:
    """None when absent; else its mtime and whether it is a non-empty mapping. One that a
    script wrote also says which (`written_by`) and, while it still lacks the Mind's
    words, the step that asked for them (`wordless_at`)."""
    path = session_dir / HANDOFF_NAME
    try:
        mtime = path.stat().st_mtime
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Not UTF-8 text, so not a YAML handoff. Left uncaught it reached
        # main()'s crash handler, which fails OPEN ().
        return {"mtime": mtime, "iso": _iso(mtime), "valid": False}
    except OSError:
        return None
    doc = None
    try:
        import yaml  # type: ignore
        doc = yaml.safe_load(text)
        valid = isinstance(doc, dict) and bool(doc)
    except ImportError:
        valid = bool(text.strip())  # no parser: non-empty is the best available
    except Exception:
        valid = False
    info = {"mtime": mtime, "iso": _iso(mtime), "valid": valid}
    summary = doc.get("session_summary") if isinstance(doc, dict) else None
    if isinstance(summary, dict) and summary.get("written_by"):
        info["written_by"] = str(summary["written_by"])
        # A next_focus that somebody has since put their own words into is not wordless.
        if summary.get("wordless_at") and str(doc.get("next_focus")).startswith(NO_WORDS):
            info["wordless_at"] = str(summary["wordless_at"])
    return info


def decide(handoff: Optional[Dict[str, Any]], ref: Optional[Dict[str, Any]],
           override: Optional[str], step: str = "") -> Dict[str, Any]:
    """Pure verdict. Returns {verdict, decision, rc}. A handoff without the Mind's words
    passes only at the step that has asked for them already."""
    if handoff is None:
        verdict = "absent"
    elif not handoff["valid"]:
        verdict = "invalid"
    elif ref is None:
        verdict = "unverifiable"
    elif handoff["mtime"] < ref["epoch"]:
        verdict = "stale"
    elif handoff.get("wordless_at"):
        verdict = "wordless"
    else:
        verdict = "fresh"
    if verdict == "fresh":
        return {"verdict": verdict, "decision": "pass", "rc": 0}
    if override:
        return {"verdict": verdict, "decision": "override", "rc": 0}
    if verdict == "wordless" and handoff["wordless_at"] == step:
        return {"verdict": verdict, "decision": "pass", "rc": 0}
    return {"verdict": verdict, "decision": "block", "rc": 1}


def own_words(parts: Optional[List[str]]) -> str:
    """What the Mind put after --next; '' for nothing, and for the printed blank left as it is."""
    text = " ".join(parts or []).replace(NEXT_BLANK, " ").strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()
    return text if any(c.isalnum() for c in text) else ""


def session_number() -> int:
    try:
        from _paths import WORLD_DIR  # type: ignore
        meta = json.loads((Path(WORLD_DIR) / "aspirations-meta.json").read_text(encoding="utf-8"))
        return int(meta.get("session_count") or 0)
    except Exception:  # noqa: BLE001 -- a missing counter must not cost the handoff
        return 0


def goals_completed(session_dir: Path) -> Optional[int]:
    """This session's count, or None once consolidation has reset working memory."""
    try:
        import yaml  # type: ignore
        wm = yaml.safe_load((session_dir / "working-memory.yaml").read_text(encoding="utf-8"))
        return int(wm["slots"]["loop_state"]["goals_completed"])
    except Exception:  # noqa: BLE001
        return None


def write_handoff(session_dir: Path, payload: Dict[str, Any]) -> str:
    """Write handoff.yaml through its one builder. '' on success, else the builder's complaint."""
    if not session_dir.is_dir():  # an agent that is not here: create nothing for it
        return f"{session_dir.as_posix()} is not there"
    try:
        out = subprocess.run([sys.executable, str(SCRIPT_DIR / "handoff-yaml-build.py"),
                              "--output-path", str(session_dir / HANDOFF_NAME)],
                             input=json.dumps(payload), capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return type(exc).__name__
    return "" if out.returncode == 0 else (out.stdout or out.stderr).strip()[:500]


def _amend_handoff(session_dir: Path, focus: str, wordless_at: str) -> str:
    """Give a handoff that a script wrote in this stop its next_focus, and keep the rest of it."""
    def change(doc):
        doc["next_focus"] = focus
        doc["timestamp"] = _iso(dt.datetime.now().timestamp())
        doc["session_summary"].pop("wordless_at", None)
        if wordless_at:
            doc["session_summary"]["wordless_at"] = wordless_at
        return doc
    try:
        from _fileops import locked_modify_yaml  # type: ignore
        locked_modify_yaml(session_dir / HANDOFF_NAME, change)
    except Exception as exc:  # noqa: BLE001 -- the caller prints it
        return f"{type(exc).__name__}: {exc}"[:500]
    return ""


def _replaced_text(session_dir: Path, handoff, ref) -> List[str]:
    """What the handoff that is about to be replaced says, quoted. An unreadable one of THIS
    stop: the words that broke the YAML are the Mind's. An EARLIER session's: /boot deletes the
    one that it has read, so one that is still here may have reached nobody."""
    if handoff is None:
        return []
    earlier = ref is not None and handoff["mtime"] < ref["epoch"]
    text = (session_dir / HANDOFF_NAME).read_text(encoding="utf-8", errors="replace")
    if handoff["valid"] and earlier:
        import yaml  # type: ignore
        said = str(yaml.safe_load(text).get("next_focus") or "").strip()
        head = (f"The handoff of {handoff['iso']}, from an earlier session, was still here, so "
                "perhaps nobody has read it.")
    elif not handoff["valid"] and not earlier:
        said, head = text.strip(), f"The handoff written at {handoff['iso']} was not readable as YAML."
    else:
        return []
    return [f"{head} It said: {said[:QUOTED_MAX]}"] if said and not said.startswith(NO_WORDS) else []


def put_handoff(session_dir: Path, handoff, ref, verdict: str, *, words: str = "",
                step: str = "", why: str = "") -> str:
    """Write the handoff: with the Mind's words, or without any and marked with `step`.
    '' on success, else what went wrong."""
    focus = words or NO_WORDS + (f" Its reason: {why}" if why else "")
    wordless_at = "" if words else step
    if verdict in ("wordless", "fresh"):
        return _amend_handoff(session_dir, focus, wordless_at)
    summary = {"goals_completed": goals_completed(session_dir), "goals_failed": None,
               "key_outcomes": _replaced_text(session_dir, handoff, ref),
               "written_by": GATE_ID}
    if wordless_at:
        summary["wordless_at"] = wordless_at
    # None = not known here. The builder would put 0 for a missing hypotheses_pending.
    return write_handoff(session_dir, {
        "session_number": session_number(),
        "hypotheses_pending": None,
        "next_focus": focus,
        "first_action": {"goal_id": None, "reason": "select normally"},
        "session_summary": summary,
    })


def _detail(verdict: str, handoff_rel: str, handoff, ref) -> str:
    if verdict == "absent":
        return f"{handoff_rel} does not exist"
    if verdict == "invalid":
        return f"{handoff_rel} is empty or not a YAML mapping"
    if verdict == "stale":
        return (f"{handoff_rel} was last written {handoff['iso']}, BEFORE this stop "
                f"began at {ref['iso']} ({ref['kind']}) — it is an earlier session's")
    if verdict == "wordless":
        return f"{handoff_rel} holds only what this script knows by itself"
    return (f"nothing marks when this stop began (no {CHECKPOINT_NAME}, no "
            f"{TARGET_MODE_NAME}), so {handoff_rel} ({handoff['iso']}) cannot be dated")


def next_command(step: str, agent: str = "") -> str:
    """The one command that writes the handoff, as the Mind types it."""
    who = f"MIND_AGENT={agent} " if agent else ""
    at = "" if step == "D7" else f" --step {step}"
    return f'{who}bash core/scripts/stop-handoff-check.sh{at} --next "{NEXT_BLANK}"'


def _refusal(verdict: str, detail: str, agent: str, step: str, problem: str) -> str:
    steps = []
    if verdict == "unverifiable":
        steps.append(f"Re-stamp the stop start: MIND_AGENT={agent} bash core/scripts/"
                     "stop-checkpoint.sh write --target-mode <the target_mode cached at GS-0>")
    steps.append("Run this one command, with your own words in place of the <...>. It writes the "
                 f"handoff for you:\n     {next_command(step, agent)}")
    if step == "D7":
        steps.append("Re-run the D7 command unchanged.")
        steps.append("Once that re-run passes, run D7.05 and D7.1 — they finish the stop.")
        head = ("⛔ STOP NOT FINISHED — no handoff with your words was written during this stop: "
                f"{detail}.\nD7 refused to set the post-stop mode.")
    else:
        # Pre-flush site: nothing is refused yet, so no D7/D7.1 wording here.
        steps.append("Continue the stop.")
        head = ("⛔ NO HANDOFF YET — none with your words was written during this stop: "
                f"{detail}.\nWrite it now, at {step}, so D6.62's commit and D6.7's flush carry it.")
    numbered = "\n".join(f"  {i}. {s}" for i, s in enumerate(steps, 1))
    notes = []
    if problem:
        notes.append(f"This script could not write the handoff: {problem}\n" + (
            "If that stays so, re-run D7 with --proceed-without-handoff \"<why>\" added right "
            "after stop-handoff-check.sh. That records the reason and lets the stop finish."
            if step == "D7" else
            "If that stays so, continue the stop: the check runs once more at its end."))
    elif verdict != "unverifiable":
        notes.append("Until then the next session finds a handoff that says you left no words.")
    notes.append("(For locked decisions and known blockers there is a long form, Step 9 of "
                 f"core/config/{DIGEST.name}. A handoff written that way is kept as it is.)")
    return f"{head}\n\nDo this now:\n{numbered}\n\n" + "\n".join(notes)


def _log(decision: str, verdict: str, payload: Dict[str, Any],
         override: Optional[str], step: str = "D7",
         gate_error: Optional[str] = None) -> None:
    try:
        import _gate_log  # type: ignore
        _gate_log.log(GATE_ID, decision, caller=f"aspirations-graceful-stop {step}",
                      trigger_matched=verdict, payload=payload,
                      override_reason=override if decision == "override" else None,
                      gate_error=gate_error)
    except Exception:
        pass  # telemetry must never change the verdict


def main(argv=None) -> int:
    """A crash here must not strand the stop: the mode flip is chained behind
    this rc (guard-409), so any unexpected error fails OPEN — loudly, and
    without claiming a handoff. A bad command line still exits 2 (argparse)."""
    try:
        return _main(argv)
    except Exception as e:  # noqa: BLE001 — every internal fault fails open
        print(f"Handoff NOT VERIFIED — stop-handoff-check crashed "
              f"({type(e).__name__}: {e}); failing open.")
        _log("fail_open", "crash", {"error": f"{type(e).__name__}: {e}"}, None,
             gate_error=f"{type(e).__name__}: {e}")
        return 0


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", default=None)
    ap.add_argument("--session-dir", default=None,
                    help="the agent's session dir (default: resolved from the agent)")
    ap.add_argument("--next", nargs="*", default=None, metavar="WORDS",
                    help="your own words for the next session; writes the handoff unless "
                         "Step 9 already did")
    ap.add_argument("--proceed-without-handoff", dest="override", default=None,
                    metavar="WHY")
    ap.add_argument("--step", choices=("D4.1", "D7"), default="D7",
                    help="the graceful-stop step running the check (wording + telemetry)")
    args = ap.parse_args(argv)
    override = (args.override or "").strip() or None

    agent = (args.agent or os.environ.get("MIND_AGENT")
             or os.environ.get("MIND_AGENT") or "").strip()
    if args.session_dir:
        session_dir = Path(args.session_dir)
    elif agent:
        os.environ["MIND_AGENT"] = agent  # before _paths resolves anything
        from _paths import agent_state_dir  # type: ignore
        session_dir = Path(agent_state_dir(agent))
    else:
        print("Handoff NOT VERIFIED — stop-handoff-check could not resolve the agent "
              "(no --agent, MIND_AGENT or MIND_AGENT); failing open.")
        _log("fail_open", "no-agent", {}, None, args.step,
             gate_error="no agent resolved (no --agent, MIND_AGENT or MIND_AGENT): "
                        "handoff check skipped")
        return 0

    handoff = inspect_handoff(session_dir)
    ref = resolve_reference(session_dir)
    result = decide(handoff, ref, override, args.step)
    verdict = result["verdict"]
    words = own_words(args.next)
    wrote, problem = None, ""
    if verdict == "fresh":  # the Mind's own stays as it is; one that a script wrote takes the words
        wrote = "words" if words and handoff.get("written_by") else None
    elif verdict != "unverifiable":  # a handoff that nothing dates may be this stop's: leave it
        wrote = "words" if words else None if result["decision"] == "pass" else "facts"
    if wrote:
        problem = put_handoff(session_dir, handoff, ref, verdict, words=words, step=args.step,
                              why=override or "")
    handoff_path = session_dir / HANDOFF_NAME
    # as_posix(), not str(): the message names the path the same way on every
    # platform. str() of a WindowsPath printed backslash separators ().
    try:
        handoff_rel = handoff_path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        handoff_rel = handoff_path.as_posix()
    payload = {"agent": agent or None, "handoff": handoff, "reference": ref,
               "wrote": wrote, "problem": problem or None}

    if wrote == "words" and not problem:
        result = {"decision": "pass", "rc": 0}
        print(f"Handoff saved — {handoff_rel} now carries your words to the next session:\n"
              f"  {words}\n"
              "If a piece is missing there, the shell took it: run the command again with a "
              "backslash before each ` and $. The new words replace these.")
    elif result["decision"] == "pass" and verdict == "wordless":
        print(f"Handoff without your words — {handoff_rel} holds only what this script knows by "
              "itself." + ("" if args.step == "D7" else
                           f" To add yours: {next_command(args.step, agent)}"))
    elif result["decision"] == "pass":
        print(f"Handoff saved — {handoff_rel} written {handoff['iso']}, after this "
              f"stop began at {ref['iso']} ({ref['kind']})."
              + (f" The words after --next could not be added: {problem}" if problem else
                 " You wrote it yourself, so it stays as it is, without the words after --next."
                 if words else ""))
    else:
        detail = _detail(verdict, handoff_rel, handoff, ref)
        if result["decision"] == "override":
            print(f"Handoff NOT saved — {detail}. Proceeding without it: {override} "
                  f"(logged as gate {GATE_ID} decision=override)."
                  + (f" This script could not write one either: {problem}" if problem else
                     " The next session finds that reason and what this script knows by itself."
                     if wrote else ""))
        else:
            print(_refusal(verdict, detail, agent or "<agent>", args.step, problem))
    _log(result["decision"], verdict, payload, override, args.step)
    return result["rc"]


if __name__ == "__main__":
    sys.exit(main())
