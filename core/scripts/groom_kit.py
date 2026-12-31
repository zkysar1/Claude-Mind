#!/usr/bin/env python3
"""groom_kit.py - the kit one candidate-grooming bite rebuilds by hand every firing (gap-353, ).

Six subcommands, one per hand-built scratch file the gap records (42 encounters, 5 agents), and two for the
fixed parts of the recurring close that follows the readback:

  prep      groom.py bite output -> slice files (ids, the previous ledger notes, the fields a verdict keys
            on), a closed read-only brief with the RESOLVED external paths, one delegate prompt per slice
            that passes agent-spawn-check unedited, and manifest.json (the bite ids, the bite header and the
            window start, saved at claim time). --from-engine runs groom-bite.sh itself, as the skill's hand
            redirect did, and saves its stdout unedited as <out>/bite.json; a non-zero exit stops prep (rc 1).
  show      the three note fields of goals, printed whole: outcome_note, outcome_notes, progress_note.
  check     lint a verdicts file against the manifest: one verdict per bite id, none missing, none doubled,
            every keep note a measured clause, the promote count inside the budget, the engine's argument
            rules, no non-ASCII text, no 41-character hex run, no key-shaped token.
  apply     send the verdicts through groom-verdict.sh, ONE send per id, bounded per call and resumable;
            --dry-run asks the engine to validate every verdict and writes nothing. It runs check's lint first
            and prints its report on every run, so a refused file reads the same PROBLEM lines as check.
  readback  read the ledger back by id across the world file AND every agent-store file: one row per
            verdict, the note compared by KEY per verdict class, zero empty keep notes in the window, and
            six fixture controls that must fire before any count is believed. The last line is RESULT
            ok= missing= duplicate= mismatch= expected= rows= bytes=; ids outside the bite are named on the
            window line (ten at most; the report file holds them all). A ledger read of zero bytes is rc 1 and
            prints no RESULT, and a verdicts file that names no ids is refused. It then logs each verdict it read
            back OK with the slice fields it was judged on (FEATURES_NAME, training data for a later model);
            a failed log is one stderr line and changes no output and no exit code.
  close-file the closure summary file: the label line, one OUTCOME stub per verification outcome of the goal
            record and the readback RESULT line copied from readback-report.json (exit 2: fill the stubs, run it
            again); the second run checks every stub is filled and the RESULT line unchanged, then runs
            verify-preflight.sh on the file.
  archive   the experience record the deep close obliges: the record id built ONCE from goal and firing, a COPY of
            the trace archived, the record read back by the id the archive printed, and only then the trace
            removed and the force_experience_archival sentinel cleared through sentinel-clear-guarded.sh. A record
            that does not read back leaves the trace and the sentinel in place (exit 3).
  selftest  run the must-fail controls on fixtures and print each arm.

This script only reads and sends. Every write to the candidate tier goes through groom-verdict.sh, the one
writer the engine bounds (I4); the delegates are never handed it (rb-13275). archive writes only through
experience-archive-goal.sh and sentinel-clear-guarded.sh, and removes only the trace it archived. readback's
one write is the append-only features log, through _fileops.locked_append_jsonl_many.

MEASURED FACTS THE CODE RESTS ON (rb-7673: a companion script's header is a store retrieval never reaches,
so the facts live here; each from the g-353-202 record or a read taken 2026-11-24 on 5,194 ledger rows):
  1. A ledger row is {ts, agent, goal_id, verdict, evidence} and evidence is a DICT. keep, shelve and demote carry
     evidence.note; merge, close-moot and rb-route carry evidence.outcome_note; promote carries
     evidence.progress_note on 468 rows, a non-null outcome_note on 245 and NO note on 249 of 962. A comparer
     that reads len(evidence) reads the number of keys (gap-442, bravo it514).
  2. groom-ledger.sh prints 50 rows unless --limit is passed (total_rows 3,326 beside len(rows) 50, zeta
     firing 31); the kit passes --limit and refuses a read where rows differ from matched or truncated is true.
  3. An agent-store promote, merge or close-moot is ledgered in agents/<agent>/candidate-grooming-ledger.jsonl,
     a file groom-ledger.sh never opens (g-115-13318, still a candidate); an agent-store KEEP is ledgered in
     the world file (zeta firing 32). The kit reads both and requires one row per verdict across the union.
  4. A keep writes only its ledger row (g-115-12913): a failed append exits rc 1 and, with no row for the
     id, one resend is safe. A promote, merge, close-moot or rb-route row is appended by the DAEMON at commit,
     minutes after a client timeout gives up: it is NEVER resent in the same run (rule 32, rb-13176,
     guard-7374). The runner holds such an id as UNKNOWN until a later run finds its row or --resend-unknown.
  5. One groom-verdict.sh call takes 7 to 24 s under load, and a batch of 18 passed the 120 s Bash limit after
     15 verdicts (bravo, 2026-11-03): apply stops after --max-calls sends or --deadline-seconds and says RESUME.
  6. A delegate that ran groom-verdict.sh itself wrote 18 keeps with note '' (echo firing 18, rb-13275): the
     brief forbids every writer, apply is the only writer, check refuses an empty or unmeasured keep note.
  7. world/ and meta/ are EXTERNAL directories: a delegate told only "meta/skill-gaps.yaml" reported the file
     absent (rule 26). The brief carries the resolved absolute paths.
  8. aspirations-query.sh has no --source option (refused as unknown, third rebuild): show never passes one.
  9. The slice must carry deferred_until and resolves_by: 9 of 9 deferred ids came back keep when the
     renderer left them out (rb-101082). A read-only delegate over-proposes promotes unless the brief carries
     each necessity class with its definition (rb-101866): the brief prints groom.py NECESSITY_CLASSES.
 10. A readback must test content per row, not presence (rb-100835), and its must-fail arms must be seen red
     (a blank-note control that could not fire stayed silent over a blanked note, zeta firing 32).
 11. The close was re-derived from the sources by hand (firing 44, 2026-12-15), and the record id
     exp-<goal>-groom-firing-<N> was typed three times into a call that consumes the trace: a wrong slug lands the
     record under another id and the guarded clear then reads the wrong one (guard-3271, guard-5686). The daemon
     suffixes a taken id with the date (experience_write._uniquify_id), so the read-back uses the id it printed.

Exit codes: 0 done and read back | 1 usage or plumbing | 2 work remains (resume the same command) |
3 the verdicts are not fit to send (lint, an engine refusal, a control that did not fire) |
4 an outcome is UNKNOWN (a non-keep write timed out, or came back rc 7, with no row yet: recheck later, never resend blindly).
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  guard-580: never a bare "bash" argv
from groom import CITE_RE, NECESSITY_CLASSES, _cite_ids  # noqa: E402  the engine's own rules, so the kit cannot drift

KIT_VERSION = 1
KIT_CMD = "bash core/scripts/groom-kit.sh"
VERDICTS = ("promote", "merge", "rb-route", "close-moot", "keep", "shelve")
LEDGER_ONLY = ("keep", "shelve")  # write only their ledger row, so a missing row is safe to resend once
TO_STATUS = {"promote": "pending", "merge": "superseded", "rb-route": "skipped",
             "close-moot": "skipped", "keep": "candidate", "shelve": "candidate", "demote": "candidate"}
NOTE_REQUIRED = ("keep", "shelve", "merge", "close-moot", "rb-route")  # a promote row may carry no note (249 of 962)
NECESSITY = tuple(sorted(NECESSITY_CLASSES))
# A delegate prompt is a whole brief that passes agent-spawn-check unedited (guard-323): the builder prints the
# Role line and the AGENT CONTEXT banner. 1100 tokens measured 3,599 B against 9,456 B by default (firing 71).
PRIMER_CATEGORY, PRIMER_MAX_TOKENS = "candidate-grooming", 1100
# Stated in the brief as prose, which does not stop a delegate: one of four passed a 600-call bound (firing 70).
DELEGATE_MAX_CALLS, DELEGATE_MAX_MINUTES = 600, 45
RC_OK, RC_ERROR, RC_REMAINING, RC_REFUSED, RC_UNKNOWN = 0, 1, 2, 3, 4
ENGINE_APPLIED, ENGINE_STALE, ENGINE_CAP, ENGINE_INVALID, ENGINE_PARTIAL, ENGINE_DEFERRED = 0, 4, 5, 6, 7, 8
HOLD_OUTCOMES = ("UNKNOWN", "PARTIAL")  # a non-keep whose ledger row may still be coming: never resent blind
OUTSIDE_NAMED = 10  # outside ids named on the readback window line; readback-report.json holds them all
# agents/<agent>/: one row per verdict readback confirmed, with the slice fields it was judged on (item 513).
# Nothing reads it yet: it is the labelled set a later small model would learn verdicts from.
FEATURES_NAME = "candidate-grooming-features.jsonl"
AGENT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

HEX_RUN = re.compile(r"[0-9a-fA-F]{41,}")
KEY_SHAPES = (re.compile(r"AKIA[0-9A-Z]{16}"), re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
              re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"))
MEASURED = re.compile(r"[0-9/]")  # a measured clause leaves a number, an id or a path
TRIVIAL_KEEP = re.compile(r"^\W*(keep|kept|still (valid|open|true|holds)|no change|unchanged|ok|n/?a)\W*$", re.I)
BAD_OUT = (re.compile(r"/tmp/claude-[^/]*/"), re.compile(r"/scratchpad(/|$)"),
           re.compile(r"/sessions/[^/]+/scratch(/|$)"), re.compile(r"/session/scratch(/|$)"))


class KitError(Exception):
    def __init__(self, rc, message):
        super().__init__(message)
        self.rc = rc


def now_stamp():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def agent_part(name):
    return str(name or "").split("@", 1)[0].strip().lower()


def norm(text):
    return " ".join(str(text or "").split())


def read_jsonl(path):
    """(rows, malformed_count, byte_count); a missing file reads as zero rows and zero bytes."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return [], 0, 0
    rows, malformed = [], 0
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            malformed += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            malformed += 1
    return rows, malformed, len(raw)


def append_jsonl(path, obj):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def refuse_bad_out(out):
    text = str(out)
    for pat in BAD_OUT:
        if pat.search(text):
            raise KitError(RC_ERROR, "--out %s is a harness scratch location the hooks refuse; use "
                                     "agents/<agent>/temp/scratch/<session>/<name>/ (no-scratchpad.md)" % text)


# --- pure: ledger rows, slices, the brief -------------------------------------------------------------

def note_of(row):
    """The note text of one ledger row, by KEY per verdict class (measured fact 1)."""
    ev = row.get("evidence")
    if not isinstance(ev, dict):
        return ""
    verdict = row.get("verdict")
    if verdict in LEDGER_ONLY + ("demote",):
        keys = ("note",)
    elif verdict == "promote":
        keys = ("progress_note", "outcome_note")
    else:
        keys = ("outcome_note",)
    for key in keys:
        val = ev.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def prior_notes(rows, goal_id, keep_last=3, max_chars=4000):
    """(rows_total, empty_note_rows, the last keep_last NON-EMPTY notes oldest first): the last non-empty
    note carries the flip, so an empty row never takes a slot (node it952)."""
    mine = sorted((r for r in rows if r.get("goal_id") == goal_id), key=lambda r: str(r.get("ts")))
    with_note = [(r, note_of(r)) for r in mine]
    kept = [(r, n) for r, n in with_note if n.strip()][-keep_last:]
    notes = [{"ts": r.get("ts"), "agent": r.get("agent"), "verdict": r.get("verdict"),
              "note": n[:max_chars], "note_chars": len(n), "truncated": len(n) > max_chars} for r, n in kept]
    return len(mine), sum(1 for _, n in with_note if not n.strip()), notes


def split_slices(ids, per_slice=5):
    """Contiguous slices of at most per_slice ids, sizes balanced (20 ids at 5 -> A..D of 5 each)."""
    if per_slice < 1:
        raise KitError(RC_ERROR, "--per-slice must be at least 1")
    ids = list(ids)
    if not ids:
        return []
    k = -(-len(ids) // per_slice)
    base, extra = divmod(len(ids), k)
    out, i = [], 0
    for n in range(k):
        size = base + (1 if n < extra else 0)
        name = chr(65 + n) if n < 26 else "S%d" % n
        out.append({"name": name, "ids": ids[i:i + size]})
        i += size
    return out


RECORD_FIELDS = ("priority", "status", "category", "work_class", "created_at", "last_modified",
                 "deferred_until", "defer_reason", "resolves_by", "intended_agent", "claimed_by",
                 "participants", "recurring")


def build_entry(bite_row, record, ledger_rows, keep_last=3):
    gid = bite_row["goal_id"]
    total, empty, notes = prior_notes(ledger_rows, gid, keep_last)
    rec = record or {}
    entry = {"id": gid, "title": bite_row.get("title") or rec.get("title"),
             "aspiration_id": bite_row.get("aspiration_id"), "tier": bite_row.get("tier"),
             "focus_lane": bite_row.get("focus_lane"), "product_outcome": bite_row.get("product_outcome"),
             "moves_on_touch": bite_row.get("moves_on_touch"), "bite_created": bite_row.get("created"),
             "holds": bite_row.get("holds"), "owes": bite_row.get("owes")}
    for key in RECORD_FIELDS:
        entry[key] = rec.get(key) if rec else bite_row.get(key)
    entry["record_read"] = bool(rec)
    entry["field_chars"] = ({k: len(str(rec.get(k) or "")) for k in ("description", "outcome_note", "progress_note")}
                            if rec else {})
    entry["ledger_rows_total"] = total
    entry["ledger_empty_note_rows"] = empty
    entry["never_ruled"] = total == 0
    entry["previous_ledger_notes"] = notes
    return entry


def render_brief(manifest):
    """The closed read-only brief: what a delegate may do, the resolved paths, the output it owes."""
    paths = manifest["paths"]
    budget = (manifest.get("header") or {}).get("promote_budget") or {}
    kit = KIT_CMD
    lines = [
        "# Grooming delegate brief (closed, read-only) - kit v%d" % KIT_VERSION,
        "",
        "## Closed: you write NOTHING, anywhere",
        "",
        "Operating rule 22 of the knowledge-tree node candidate-tier-grooming-operating-rules, and rb-13275, govern",
        "this brief: you read and you propose, you never write. No verdict, goal, board, git or file write. Never run",
        "groom-verdict.sh, any aspirations-*.sh writer, board-post.sh, a git commit or push, or a redirect into a",
        "file. The orchestrator is the only writer and writes each verdict in its own words after re-reading every",
        "id and sha you cite; a keep from you is a PROPOSAL. A delegate that ran the writer itself once wrote 18",
        "keeps with empty notes.",
        "Never list or search recursively under the audit-reports tree of the world path (no find, grep -r, ls -R",
        "or tree): open a named file, or count with grep -c. A recursive search printed sealed run names (guard-7665).",
        "A store file is read only through its script (groom-kit.sh show, aspirations-query.sh, the *-read.sh",
        "wrappers), never by parsing it yourself (no inline python or jq over a *.jsonl; grep -c is fine). If a",
        "command is refused, report it: never rerun a refused command in another form (rb-103535, guard-100008).",
        "",
        "## This bite",
        "",
        "Agent: %s. Queue: %s. Prepared %s. Bite: %d ids in %d slices." % (
            manifest["agent"], manifest["source"], manifest["created_at"], len(manifest["bite_ids"]),
            len(manifest["slices"])),
        "",
        "## Paths (resolved; world/ and meta/ are EXTERNAL directories, not repo-relative)",
        "",
        "    WORLD_PATH=%s" % paths["world"],
        "    META_PATH=%s" % paths["meta"],
        "",
        "A bare world/... or meta/... path does not exist from the repo root. Read anything under them through",
        "the absolute paths above. An absence claim about a file under world/ or meta/ is a zero until you have",
        "read it through these paths (operating rule 26).",
        "",
        "## What to do for EVERY id in your slice file",
        "",
        "1. Read the record WHOLE: bash core/scripts/groom-kit.sh show <id>  (prints outcome_note, outcome_notes and",
        "   progress_note whole, with the head fields). aspirations-query.sh takes no --source option.",
        "2. Read the slice entry: priority, status, deferred_until, resolves_by and the previous ledger notes. A",
        "   deferred or dated candidate is read against its date; the last non-empty previous note carries its flip.",
        "3. Try to FALSIFY keeping it with only four evidence classes: (a) the work landed, (b) a named goal",
        "   supersedes it, (c) a duplicate confirmed by reading BOTH records, (d) a premise a measurement falsified.",
        "   Age is never evidence (guard-7567). A 'named goal supersedes it' stays a hypothesis until the named",
        "   goal's own record is read for this id (rb-101243).",
        "4. Else name the premise you RE-MEASURED, or the dependency that gates it: the exact command, the exact",
        "   file path and the count it printed.",
        "5. An entry whose holds is set leads the bite because other work waits on it: waited_on_by names the open",
        "   goals that wait on it, needed_by those of them that are HIGH or in progress, closing_tail the nearly",
        "   done aspiration it keeps open. A promote of it names necessity blocker (cite a needed_by goal) or",
        "   closing (cite the aspiration); a keep says why that work waits on.",
        "6. Before you propose a close-moot or a merge, list every note on the record (outcome_note, outcome_notes,",
        "   progress_note) and every deferred_outcomes entry with no disposition (owes in the slice: an outcome",
        "   another goal handed to this one), each with the id of the live record that already carries it, or the",
        "   word none. A record with a none is a shelve, not a close (rb-102223, rb-102212). A merge hands the",
        "   owed outcomes to its survivor by itself.",
        "",
        "## Verdicts you may propose",
        "",
        "keep | promote | merge (needs a live survivor id) | close-moot | rb-route (needs an rb id) | shelve.",
        "shelve means a live idea with no near-term need: it stays a candidate in tier 3, is read last, and comes",
        "back by itself when other work waits on it. Its note says what the goal asks for and what need would",
        "bring it back. Keep only what you expect to promote soon: tier 2 is the work right behind the committed",
        "work, and the owner wants it stable (2026-12-09). Age is never the reason for a shelve (guard-7567).",
        "promote means NEEDED NOW. Ask first: IF NOBODY DOES THIS IN THE NEXT TWO WEEKS, IS SOMEBODY OUTSIDE THE",
        "FLEET HURT, OR CAN A NAMED PIECE OF WORK THAT MATTERS NOT FINISH? If neither, it is a keep or a shelve,",
        "however true, ready and small it is. Of 111 promotes read again blind on 2026-12-26, 23 passed that",
        "question, and none of the 43 that touched only the fleet's own tools and records did. A promote is also",
        "complete, ungated, still true and executable now, and names its necessity",
        "class: %s, and cites the goal, aspiration, board, rb or guard ids that show the need. A read-only" % " | ".join(NECESSITY),
        "delegate over-proposes promotes: apply the necessity test before you write one (rb-101866). Flag the",
        "strongest promote. Promote slots left this firing: %s of cap %s (HIGH uncapped: %s); when promote-worthy" % (
            budget.get("remaining"), budget.get("cap"), budget.get("high_uncapped")),
        "ids outnumber the slots, order them by a dated consequence, then the lane that executes it, then leverage",
        "(rule 23).",
        "",
        "Necessity classes (a promote names one; a row that fits none is a keep, rb-101866):",
        *["- %s: %s" % (name, meaning) for name, meaning in NECESSITY_CLASSES.items()],
        "supply fills a gap, never a wish: while the queue is short the engine's cap is the gap, so give the slots",
        "to the goals that matter most, and give each supply promote its own reason.",
        "",
        "## Rules for what you report",
        "",
        "- Every count is PRINTED by a command and copied. Never compute a count by hand (a draft said 21 where the",
        "  script printed 390).",
        "- A premise re-run names ONE exact file path and runs a same-file control that must come back positive.",
        "  Never a glob with head -1 or tail -1: it measured a different file than its control four times.",
        "- Every check line carries the repo path and the tip it ran at (one delegate tagged five checks with the",
        "  wrong repo's tip).",
        "- A keep gated on a remote read is a statement about YOUR tools: propose promote and name the read when the",
        "  orchestrator's canonical probe wrapper can make it.",
        "- Every keep names the premise you measured AND what would change it (a flip clause). An empty or",
        "  restating note is not a keep.",
        "- A keep of a future-dated id quotes its deferred_until in the note. The engine refuses a promote of",
        "  it (exit 8): never propose one.",
        "- Never print a repository's owner or organisation name, or a full URL: name a repo by its short name",
        "  only.",
        "",
        "## Bound",
        "",
        "Stop at %d tool calls or %d minutes, whichever comes first: report the ids you finished and name the rest" % (
            DELEGATE_MAX_CALLS, DELEGATE_MAX_MINUTES),
        "as not read.",
        "",
        "## Output (at most 1,400 words)",
        "",
        "One line per id, fixed columns:",
        "",
        "    ID | PROPOSED | CLASS a/b/c/d/none | PREMISE RE-MEASURED (command, path, count) | FLIP | CHECKED AT (repo, tip)",
        "",
        "Under a close-moot or merge line, add the note list of step 6.",
        "",
        "Then the list of commands you ran. Nothing else.",
        "",
        "Slice files and prompts are in %s; the kit is: %s <prep|show|check|apply|readback>." % (paths["out"], kit),
        "",
    ]
    return "\n".join(lines)


def render_prompt(name, slice_path, brief_path, primer, ids):
    """One delegate's whole brief: passes agent-spawn-check unedited (guard-323, guard-8033), says guard-7937."""
    return primer.rstrip() + "\n\n" + (
        "Deliverables: your final reply, one report line per goal id in %s (%s). You write no file.\n\n"
        "Do not stop, kill or signal any process; if one looks stale, report it instead.\n\n"
        "You are a READ-ONLY grooming delegate. First read the brief at %s and obey it exactly: you write "
        "nothing anywhere. Then work every id in slice %s, the file %s. Reply with the report the brief "
        "asks for and nothing else.\n" % (slice_path, ", ".join(ids), brief_path, name, slice_path))


# --- pure: lint ---------------------------------------------------------------------------------------

def normalize_verdict(raw):
    if not isinstance(raw, dict):
        return None
    v = dict(raw)
    v["id"] = str(raw.get("id") or raw.get("goal_id") or "").strip()
    v["verdict"] = str(raw.get("verdict") or "").strip()
    ev = raw.get("evidence", raw.get("note"))
    v["evidence"] = "" if ev is None else str(ev).strip()
    return v


def lint_verdicts(manifest, verdicts, allow_partial=False, keep_min_chars=40):
    """Problems that would waste a send (or write a keep with no note). Pure on its inputs."""
    problems, warnings = [], []

    def bad(code, gid, detail):
        problems.append({"code": code, "id": gid, "detail": detail})

    bite = list(manifest.get("bite_ids") or [])
    bite_set = set(bite)
    entries = manifest.get("entries") or {}
    seen, counts = {}, {}
    for idx, raw in enumerate(verdicts):
        v = normalize_verdict(raw)
        if v is None or not v["id"] or not v["verdict"]:
            bad("BAD_ENTRY", None, "entry %d has no id or no verdict" % idx)
            continue
        gid, kind = v["id"], v["verdict"]
        if kind not in VERDICTS:
            bad("UNKNOWN_VERDICT", gid, "%r is not one of %s" % (kind, ", ".join(VERDICTS)))
            continue
        if gid in seen:
            bad("DUPLICATE_ID", gid, "two verdicts for one id (entries %d and %d)" % (seen[gid], idx))
            continue
        seen[gid] = idx
        counts[kind] = counts.get(kind, 0) + 1
        if gid not in bite_set and not v.get("outside"):
            bad("UNKNOWN_ID", gid, "not in the bite; set outside:true on a rule-31 coverage read")
        ev = v["evidence"]
        if kind != "keep" and not ev:
            bad("NEEDS_EVIDENCE", gid, "%s needs evidence (I5)" % kind)
        if kind == "shelve" and ev and len(ev) < keep_min_chars:
            bad("SHELVE_NOTE_THIN", gid, "%d chars: a shelve note says what the goal asks for and what need "
                "would bring it back (floor %d)" % (len(ev), keep_min_chars))
        if kind == "keep":
            if not ev:
                bad("KEEP_NOTE_EMPTY", gid, "a keep with no note is the failure rb-13275 records")
            elif TRIVIAL_KEEP.match(ev) or len(ev) < keep_min_chars:
                bad("KEEP_NOTE_THIN", gid, "%d chars: a keep note names the premise measured (floor %d)" % (len(ev), keep_min_chars))
            elif not MEASURED.search(ev):
                bad("KEEP_NOTE_UNMEASURED", gid, "no number, id or path: a measured clause leaves one")
        if (kind == "merge") != bool(v.get("survivor")):
            bad("SURVIVOR_RULE", gid, "survivor is required for merge, and only merge")
        if (kind == "rb-route") != bool(v.get("rb_id")):
            bad("RB_ID_RULE", gid, "rb_id is required for rb-route, and only rb-route")
        if kind != "promote" and (v.get("necessity") or v.get("cites")):
            bad("NECESSITY_RULE", gid, "necessity and cites apply only to promote")
        if kind == "promote":
            high = str((entries.get(gid) or {}).get("priority") or "").upper() == "HIGH"
            if not high and v.get("necessity") not in NECESSITY:
                bad("PROMOTE_NECESSITY", gid, "a non-HIGH promote needs necessity in %s" % "|".join(NECESSITY))
            cites = v.get("cites")
            if cites in (None, ""):
                warnings.append({"code": "PROMOTE_NO_CITES", "id": gid, "detail": "cite the ids that show the need"})
            elif not isinstance(cites, str):  # send() would pass str() of it, which the engine cannot split
                bad("CITES_SHAPE", gid, "cites is a %s: write one comma-separated string of ids" % type(cites).__name__)
            else:
                ids = _cite_ids(cites)
                odd = [c for c in ids if not CITE_RE.match(c)]
                if odd or not ids:
                    bad("CITES_SHAPE", gid, "%r: cites take goal, aspiration, board-message, rb or guard ids only" % (odd or cites))
                if gid in ids:
                    bad("CITES_SHAPE", gid, "a promote cannot cite the goal it promotes")
        text = "%s %s %s" % (ev, v.get("necessity") or "", v.get("cites") or "")
        if any(ord(ch) > 127 for ch in text):
            bad("NON_ASCII", gid, "evidence carries a non-ASCII character")
        if HEX_RUN.search(text):
            bad("HEX_RUN", gid, "a hex run of 41 or more characters")
        if any(p.search(text) for p in KEY_SHAPES):
            bad("KEY_SHAPED", gid, "a key-shaped token")
    if not allow_partial:
        for gid in bite:
            if gid not in seen:
                bad("MISSING_ID", gid, "a bite id with no verdict (pass --partial for a deliberate subset)")
    budget = (manifest.get("header") or {}).get("promote_budget") or {}
    remaining = budget.get("remaining")
    if isinstance(remaining, int):
        capped = [normalize_verdict(r) for r in verdicts]
        n = sum(1 for v in capped if v and v["verdict"] == "promote"
                and str((entries.get(v["id"]) or {}).get("priority") or "").upper() != "HIGH")
        if n > remaining:
            bad("PROMOTE_OVER_BUDGET", None, "%d non-HIGH promotes against %d remaining: the engine refuses the rest (rc 5)" % (n, remaining))
    return {"ok": not problems, "problems": problems, "warnings": warnings, "counts": counts,
            "verdicts": len(seen), "bite_ids": len(bite)}


# --- pure: read-back ----------------------------------------------------------------------------------

def evidence_in_note(evidence, note):
    return norm(evidence) in norm(note)


def classify(expected, pooled, goal_status=None):
    """One result per expected id. expected {id: verdict-entry or None}; pooled [(store, row)].
    States: OK MISSING DUPLICATE MISMATCH_VERDICT EMPTY_NOTE MISMATCH_NOTE MISMATCH_STATUS NOT_MOVED."""
    by_id = {}
    for store, row in pooled:
        by_id.setdefault(row.get("goal_id"), []).append((store, row))
    results = []
    for gid, v in expected.items():
        rows = by_id.get(gid, [])
        res = {"id": gid, "state": "OK", "detail": "", "rows": len(rows), "stores": sorted({s for s, _ in rows})}
        if not rows:
            res["state"] = "MISSING"
        elif len(rows) > 1:
            res["state"] = "DUPLICATE"
            res["detail"] = "; ".join("%s %s %s" % (s, r.get("ts"), r.get("verdict")) for s, r in rows)
        else:
            store, row = rows[0]
            want = (v or {}).get("verdict")
            got = row.get("verdict")
            note = note_of(row)
            ev_to = (row.get("evidence") or {}).get("to") if isinstance(row.get("evidence"), dict) else None
            if want and got != want:
                res.update(state="MISMATCH_VERDICT", detail="ledger %s, verdicts file %s" % (got, want))
            elif got in NOTE_REQUIRED and not note.strip():
                res.update(state="EMPTY_NOTE", detail="the %s row carries no note" % got)
            elif v and got in LEDGER_ONLY and note.strip() != str(v.get("evidence") or "").strip():
                res.update(state="MISMATCH_NOTE", detail="%s note is %d chars, the verdicts file's evidence %d" % (
                    got, len(note.strip()), len(str(v.get("evidence") or "").strip())))
            elif v and got not in LEDGER_ONLY and note.strip() and v.get("evidence") and not evidence_in_note(v.get("evidence"), note):
                res.update(state="MISMATCH_NOTE", detail="the %s row's note does not contain the verdicts file's evidence" % got)
            elif got in TO_STATUS and ev_to is not None and ev_to != TO_STATUS[got]:
                res.update(state="MISMATCH_STATUS", detail="row to=%s, expected %s" % (ev_to, TO_STATUS[got]))
            elif goal_status is not None and (want or got) not in LEDGER_ONLY + ("demote",):
                status = goal_status(gid)
                kind = want or got
                moved = (status != "candidate") if kind == "promote" else (status == TO_STATUS.get(kind))
                if not moved:
                    res.update(state="NOT_MOVED", detail="goal reads %s after a %s row" % (status, kind))
        results.append(res)
    return results


def run_controls(classify_fn=None):
    """Fixture arms that must come back RED: a readback whose controls were never seen red is the same
    failure one level up (zeta firing 32). Each arm is keyed by verdict class (rb-100835)."""
    fn = classify_fn or classify

    def row(verdict, note, goal_id="g-ctl-1", ts="2026-01-01T00:00:00"):
        key = "note" if verdict in LEDGER_ONLY else "outcome_note"
        return {"ts": ts, "agent": "ctl", "goal_id": goal_id, "verdict": verdict,
                "evidence": {"from": "candidate", "to": TO_STATUS[verdict], key: note}}

    def state(expected, rows):
        try:
            return fn(expected, [("ctl", r) for r in rows])[0]["state"]
        except Exception as exc:  # a control that raises has not fired
            return "RAISED:%s" % type(exc).__name__

    good_keep = {"id": "g-ctl-1", "verdict": "keep", "evidence": "measured 3 hits"}
    arms = [
        ("bogus-id reads MISSING", "MISSING", state({"g-ctl-0": good_keep}, [row("keep", "measured 3 hits")])),
        ("blank keep note reads EMPTY_NOTE", "EMPTY_NOTE", state({"g-ctl-1": good_keep}, [row("keep", "")])),
        ("blank merge note reads EMPTY_NOTE", "EMPTY_NOTE",
         state({"g-ctl-1": {"id": "g-ctl-1", "verdict": "merge", "evidence": "x 1"}}, [row("merge", "")])),
        ("flipped verdict reads MISMATCH_VERDICT", "MISMATCH_VERDICT",
         state({"g-ctl-1": good_keep}, [row("close-moot", "measured 3 hits")])),
        ("two rows read DUPLICATE", "DUPLICATE",
         state({"g-ctl-1": good_keep}, [row("keep", "measured 3 hits"), row("keep", "measured 3 hits", ts="2026-01-01T00:00:05")])),
        ("a correct row reads OK", "OK", state({"g-ctl-1": good_keep}, [row("keep", "measured 3 hits")])),
    ]
    return [{"name": n, "want": w, "got": g, "fired": w == g} for n, w, g in arms]


# --- backends -----------------------------------------------------------------------------------------

class Backend:
    """The reads and the one write the kit makes; tests substitute a fake with these methods."""

    def paths(self):
        raise NotImplementedError

    def world_ledger(self, agent=None, since=None):
        raise NotImplementedError

    def agent_ledgers(self, since=None):
        raise NotImplementedError

    def goal_record(self, goal_id):
        raise NotImplementedError

    def send(self, verdict, source, dry_run):
        raise NotImplementedError

    def primer(self):
        """build-agent-context.sh's block for a read-only researcher: the head of every delegate prompt."""
        raise NotImplementedError

    def run_script(self, name, args, stdin=None, timeout=300):
        """{rc, stdout, stderr} of core/scripts/<name> (rc None on a timeout): the close's wrappers."""
        raise NotImplementedError

    def features_store(self, agent):
        """The features log readback appends to, or None to log nothing (the default: a test backend never writes)."""
        return None

    def append_features(self, path, rows):
        from _fileops import locked_append_jsonl_many  # one lock, one write for the whole readback
        locked_append_jsonl_many(path, rows)


class RealBackend(Backend):
    def root(self):
        from _paths import PROJECT_ROOT
        return str(PROJECT_ROOT)

    def paths(self):
        from _paths import META_DIR, WORLD_DIR
        return str(WORLD_DIR), str(META_DIR)

    def features_store(self, agent):
        if "PYTEST_CURRENT_TEST" in os.environ and "GATE_LOG_ALLOW_PYTEST" not in os.environ:
            return None  # guard-1041: an incidental test never writes a live agent dir
        name = agent_part(agent)
        if not AGENT_NAME.match(name):
            raise KitError(RC_ERROR, "the manifest names no agent (%r)" % agent)
        from _paths import agent_dir
        return agent_dir(name) / FEATURES_NAME

    def _run(self, argv, timeout, encoding=None):
        return subprocess.run(argv, capture_output=True, text=True, encoding=encoding, timeout=timeout, cwd=self.root())

    def primer(self):
        argv = bash_cmd((SCRIPT_DIR / "build-agent-context.sh").as_posix(), "--category", PRIMER_CATEGORY,
                        "--role", "researcher", "--max-tokens", str(PRIMER_MAX_TOKENS))
        p = self._run(argv, 300, encoding="utf-8")  # the block holds box-drawing characters
        if p.returncode != 0 or "AGENT CONTEXT" not in p.stdout or "Role: researcher (" not in p.stdout:
            raise KitError(RC_ERROR, "build-agent-context.sh gave no AGENT CONTEXT block (rc %d, %d bytes), and the "
                           "spawn gate refuses a prompt without it: %s" % (p.returncode, len(p.stdout), p.stderr.strip()[:300]))
        return p.stdout

    def world_ledger(self, agent=None, since=None):
        argv = bash_cmd((SCRIPT_DIR / "groom-ledger.sh").as_posix(), "--limit", "1000000")
        if agent:
            argv += ["--agent", agent]
        if since:
            argv += ["--since", since]
        p = self._run(argv, 300)
        if p.returncode != 0:
            raise KitError(RC_ERROR, "groom-ledger.sh exited %d: %s" % (p.returncode, p.stderr.strip()[:300]))
        try:
            doc = json.loads(p.stdout)
        except ValueError as exc:
            raise KitError(RC_ERROR, "groom-ledger.sh printed non-JSON (%d bytes): %s" % (len(p.stdout), exc))
        rows = doc.get("rows") or []
        if doc.get("truncated") or len(rows) != doc.get("matched"):
            raise KitError(RC_ERROR, "groom-ledger.sh returned %d of %s matched rows (truncated=%s): a partial read" % (
                len(rows), doc.get("matched"), doc.get("truncated")))
        return {"store": "world", "rows": rows, "bytes": len(p.stdout), "total_rows": doc.get("total_rows")}

    def agent_ledgers(self, since=None):
        from _paths import agents_root
        stores = []
        for path in sorted(agents_root().glob("*/candidate-grooming-ledger.jsonl")):
            rows, malformed, nbytes = read_jsonl(path)
            rows = [r for r in rows if since is None or str(r.get("ts")) >= since]
            stores.append({"store": "agent:%s" % path.parent.name, "rows": rows, "bytes": nbytes, "malformed": malformed})
        return stores

    def goal_record(self, goal_id):
        p = self._run(bash_cmd((SCRIPT_DIR / "aspirations-query.sh").as_posix(), "--goal-field", "id", goal_id, "--full"), 180)
        if p.returncode != 0:
            raise KitError(RC_ERROR, "aspirations-query.sh exited %d for %s: %s" % (p.returncode, goal_id, p.stderr.strip()[:200]))
        try:
            doc = json.loads(p.stdout)
        except ValueError as exc:
            raise KitError(RC_ERROR, "aspirations-query.sh printed non-JSON for %s: %s" % (goal_id, exc))
        if isinstance(doc, list):
            doc = doc[0] if doc else None
        if isinstance(doc, dict) and isinstance(doc.get("goal"), dict):
            doc = doc["goal"]
        if not isinstance(doc, dict) or doc.get("id") != goal_id:
            raise KitError(RC_ERROR, "aspirations-query.sh found no record for %s" % goal_id)
        return doc

    def send(self, v, source, dry_run, timeout=240):
        argv = bash_cmd((SCRIPT_DIR / "groom-verdict.sh").as_posix(), "--goal", v["id"], "--verdict", v["verdict"], "--source", source)
        for flag, key in (("--evidence", "evidence"), ("--survivor", "survivor"), ("--rb-id", "rb_id"),
                          ("--rehome-to", "rehome_to"), ("--necessity", "necessity"), ("--cites", "cites")):
            val = v.get(key)
            if val not in (None, ""):
                argv += [flag, str(val)]
        if dry_run:
            argv.append("--dry-run")
        sent_at, t0 = now_stamp(), time.time()
        try:
            p = self._run(argv, timeout)
            rc, out, err = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            rc, out, err = None, "", "timeout after %ss" % timeout
        return {"rc": rc, "stdout": out, "stderr": err, "sent_at": sent_at, "seconds": round(time.time() - t0, 1)}

    def run_script(self, name, args, stdin=None, timeout=300):
        try:
            p = subprocess.run(bash_cmd((SCRIPT_DIR / name).as_posix(), *args), input=stdin, capture_output=True,
                               text=True, timeout=timeout, cwd=self.root(),
                               **({} if stdin is not None else {"stdin": subprocess.DEVNULL}))
            return {"rc": p.returncode, "stdout": p.stdout, "stderr": p.stderr}
        except subprocess.TimeoutExpired:
            return {"rc": None, "stdout": "", "stderr": "timeout after %ss" % timeout}


def pooled_rows(backend, since=None, agent=None):
    """[(store, row)] across the world ledger and every agent-store ledger, plus per-store counts."""
    w = backend.world_ledger(agent=agent, since=since)
    pooled = [(w["store"], r) for r in w["rows"]]
    stores = [{"store": w["store"], "rows": len(w["rows"]), "bytes": w["bytes"]}]
    for s in backend.agent_ledgers(since=since):
        rows = [r for r in s["rows"] if agent is None or agent_part(r.get("agent")) == agent_part(agent)]
        pooled += [(s["store"], r) for r in rows]
        stores.append({"store": s["store"], "rows": len(rows), "bytes": s.get("bytes", 0)})
    return pooled, stores


# --- apply policy -------------------------------------------------------------------------------------

def outcome_of_rc(rc):
    return {ENGINE_APPLIED: "APPLIED", ENGINE_PARTIAL: "PARTIAL", ENGINE_STALE: "STALE",
            ENGINE_CAP: "CAP", ENGINE_INVALID: "INVALID", ENGINE_DEFERRED: "DEFERRED"}.get(rc)


def engine_said(r):
    """The engine's own words for a send that did not exit 0. groom.py prints {"error": ..., "rc": ...} as its last
    stderr line; read it from the whole stream, since the stored 300-character head can cut it."""
    text = str(r.get("stderr") or "").strip() or str(r.get("stdout") or "").strip()
    try:
        return str(json.loads(text.splitlines()[-1])["error"])[:600]
    except (IndexError, ValueError, KeyError, TypeError):
        return text[-600:]


def probe_landed(backend, since, agent, goal_id):
    """A FRESH ledger read by id: a row for this agent since the window start."""
    pooled, _ = pooled_rows(backend, since=since, agent=agent)
    return any(r.get("goal_id") == goal_id for _, r in pooled)


def send_with_policy(backend, v, source, dry_run, landed_probe, retries=1, sleep=time.sleep):
    """One id. A keep or shelve with no row is resent (retries times) after a fresh ledger read; any other verdict is
    NEVER resent after a timeout or rc 1 - the daemon appends its row at commit, minutes later (rule 32)."""
    attempts, outcome = [], None
    for attempt in range(1, retries + 2):
        r = backend.send(v, source, dry_run)
        attempts.append({"attempt": attempt, "rc": r.get("rc"), "sent_at": r.get("sent_at"), "seconds": r.get("seconds"),
                         "stdout_head": str(r.get("stdout") or "")[:300], "stderr_head": str(r.get("stderr") or "")[:300],
                         "said": "" if r.get("rc") == 0 else engine_said(r)})
        rc = r.get("rc")
        if dry_run:
            outcome = "DRY_OK" if rc == 0 else "DRY_RC_%s" % rc
            if rc == 0:
                return {"id": v["id"], "verdict": v["verdict"], "outcome": outcome, "vkey": vkey(v),
                        "attempts": attempts, "at": now_stamp()}
            break
        outcome = outcome_of_rc(rc)
        if outcome:
            break
        if landed_probe(v["id"]):
            outcome = "LANDED_LATE"
            break
        if v["verdict"] not in LEDGER_ONLY:
            outcome = "UNKNOWN"
            break
        outcome = "ERROR"
        if attempt <= retries:
            sleep(5)
    return {"id": v["id"], "verdict": v["verdict"], "outcome": outcome, "attempts": attempts, "at": now_stamp()}


def plan_apply(verdicts, landed_ids, history, resend_unknown, dry_run):
    todo, held, skipped = [], [], []
    for raw in verdicts:
        v = normalize_verdict(raw)
        gid = v["id"]
        if gid in landed_ids:
            skipped.append(gid)
            continue
        last = history.get(gid)
        if (not dry_run and last and last.get("outcome") in HOLD_OUTCOMES and v["verdict"] not in LEDGER_ONLY
                and not resend_unknown):
            held.append(gid)
            continue
        todo.append(v)
    return todo, held, skipped


# --- the features log ---------------------------------------------------------------------------------

def feature_fields(entry):
    """The slice entry a verdict was judged on, less the previous notes' text (in the ledger, joined by goal_id
    and ts), plus their count and the last one's verdict. A field holding a key-shaped token or a 41-character
    hex run is withheld by name."""
    feats = {k: v for k, v in entry.items() if k != "previous_ledger_notes"}
    notes = entry.get("previous_ledger_notes") or []
    feats["previous_notes"] = len(notes)
    feats["last_noted_verdict"] = notes[-1].get("verdict") if notes else None
    withheld = []
    for k, v in feats.items():
        text = v if isinstance(v, str) else json.dumps(v)
        if HEX_RUN.search(text) or any(p.search(text) for p in KEY_SHAPES):
            withheld.append(k)
    for k in withheld:
        feats[k] = None
    if withheld:
        feats["withheld"] = sorted(withheld)
    return feats


def slice_entries(manifest):
    """({goal_id: slice entry}, [unreadable slice files]) from the slice files prep wrote."""
    entries, bad = {}, []
    for s in manifest.get("slices") or []:
        try:
            for e in json.loads(Path(s["file"]).read_text(encoding="utf-8"))["entries"]:
                entries[e["id"]] = e
        except (OSError, ValueError, KeyError, TypeError) as exc:
            bad.append("%s (%s)" % (s.get("file") if isinstance(s, dict) else s, type(exc).__name__))
    return entries, bad


def log_features(backend, manifest, expected, states, pooled):
    """Append one row per verdict readback read back OK and the verdicts file names. Never raises: the reason
    nothing (or not everything) was logged, or None."""
    try:
        path = backend.features_store(manifest.get("agent"))
        ok = [s["id"] for s in states if s["state"] == "OK" and expected.get(s["id"])]
        if path is None or not ok:
            return None
        rows = {r.get("goal_id"): (store, r) for store, r in pooled}
        entries, bad = slice_entries(manifest)
        bite = set(manifest.get("bite_ids") or [])
        logged, malformed, _ = read_jsonl(path)
        if malformed:
            return "%s holds %d malformed line(s): its rows cannot be checked for doubles" % (path, malformed)
        done = {(r.get("goal_id"), r.get("ledger_ts")) for r in logged}
        new, unread = [], [g for g in ok if g in bite and g not in entries]
        for gid in ok:
            store, row = rows[gid]
            if gid not in entries or (gid, row.get("ts")) in done:
                continue
            v, cites = expected[gid], expected[gid].get("cites")
            new.append({"ts": now_stamp(), "agent": agent_part(manifest.get("agent")), "goal_id": gid,
                        "ledger_ts": row.get("ts"), "ledger_store": store, "kit_version": KIT_VERSION,
                        "verdict": row.get("verdict"), "necessity": v.get("necessity") or None,
                        "cites_count": len(_cite_ids(cites)) if isinstance(cites, str) else 0,
                        "features": feature_fields(entries[gid])})
        if new:
            backend.append_features(path, new)
        if unread:
            return "%d of %d confirmed verdicts have no slice entry: %s" % (
                len(unread), len(ok), "; ".join(bad) or "not in the slice files")
        return None
    except Exception as exc:  # noqa: BLE001 - fail-open: the log never changes what readback reports
        return "%s: %s" % (type(exc).__name__, str(exc)[:200])


# --- commands -----------------------------------------------------------------------------------------

def load_json(path, what):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KitError(RC_ERROR, "cannot read %s %s: %s" % (what, path, exc))


def load_manifest(path):
    m = load_json(path, "manifest")
    for key in ("agent", "since", "bite_ids", "paths"):
        if key not in m:
            raise KitError(RC_ERROR, "manifest %s has no %s: not a groom-kit manifest" % (path, key))
    return m


def load_verdicts(path):
    doc = load_json(path, "verdicts file")
    if isinstance(doc, dict):
        doc = doc.get("verdicts")
    if not isinstance(doc, list):
        raise KitError(RC_ERROR, "verdicts file %s must be a JSON list (or {verdicts: [...]})" % path)
    return doc


def print_lint(report):
    print("check: %d verdicts for %d bite ids; counts %s" % (report["verdicts"], report["bite_ids"], json.dumps(report["counts"], sort_keys=True)))
    for p in report["problems"]:
        print("  PROBLEM %-20s %-14s %s" % (p["code"], p["id"] or "-", p["detail"]))
    for w in report["warnings"]:
        print("  warn    %-20s %-14s %s" % (w["code"], w["id"] or "-", w["detail"]))
    print("check: %s" % ("OK" if report["ok"] else "REFUSED (%d problem(s))" % len(report["problems"])))


def cmd_prep(args, backend=None):
    backend = backend or RealBackend()
    out = Path(args.out)
    refuse_bad_out(out)
    manifest_path = out / "manifest.json"
    if manifest_path.exists() and not args.force:  # before the engine runs: the window start must not move
        raise KitError(RC_ERROR, "%s exists: a second prep would move the readback window start (pass --force)" % manifest_path)
    if args.from_engine:  # the same call the skill's hand redirect made: groom-bite.sh with no arguments
        r = backend.run_script("groom-bite.sh", [])
        if r["rc"] != 0:
            raise KitError(RC_ERROR, "groom-bite.sh exited %s: %s" % (
                "on a timeout" if r["rc"] is None else r["rc"], (r["stderr"] or "").strip()[-300:]))
        out.mkdir(parents=True, exist_ok=True)
        bite_path = out / "bite.json"
        bite_path.write_text(r["stdout"] or "", encoding="utf-8")  # unedited; the checks below read it back
    else:
        bite_path = Path(args.bite)
    raw = bite_path.read_text(encoding="utf-8") if bite_path.exists() else ""
    if not raw.strip():
        raise KitError(RC_ERROR, "bite file %s is missing or empty: save groom-bite.sh output to it first" % bite_path)
    try:
        bite = json.loads(raw)
    except ValueError as exc:
        raise KitError(RC_ERROR, "bite file %s is not JSON (%d bytes): %s" % (bite_path, len(raw), exc))
    rows_in = bite.get("bite")
    if not isinstance(rows_in, list) or not rows_in:
        raise KitError(RC_ERROR, "bite file has no bite list (%d bytes read): not groom-bite.sh output" % len(raw))
    ids = [r.get("goal_id") for r in rows_in]
    if not all(ids) or len(set(ids)) != len(ids):
        raise KitError(RC_ERROR, "the bite holds a missing or duplicated goal_id")
    out.mkdir(parents=True, exist_ok=True)
    world, meta = backend.paths()
    stamp = now_stamp()
    ledger = backend.world_ledger()
    if not ledger["rows"]:
        raise KitError(RC_ERROR, "the ledger read returned zero rows: not a measurement")
    primer = backend.primer()  # before any file is written: a prompt without it cannot be delegated
    records, errors = {}, {}
    for gid in ids:
        try:
            records[gid] = backend.goal_record(gid)
        except KitError as exc:
            errors[gid] = str(exc)
    by_id = {r["goal_id"]: r for r in rows_in}
    entries = {gid: build_entry(by_id[gid], records.get(gid), ledger["rows"], args.keep_last) for gid in ids}
    slices = split_slices(ids, args.per_slice)
    manifest = {
        "kit": "groom-kit", "kit_version": KIT_VERSION, "agent": bite.get("agent"),
        "source": bite.get("source") or "world", "created_at": stamp, "since": stamp, "bite_ids": ids,
        "header": {k: bite.get(k) for k in ("candidates_total", "visible_to_agent", "skipped_fresh_touch",
                                            "skipped_in_flight", "promote_budget", "config", "config_source", "focus_lanes",
                                            "holding_lane")},
        "entries": {gid: {"priority": entries[gid].get("priority"), "status": entries[gid].get("status"),
                          "title": entries[gid].get("title"), "ledger_rows_total": entries[gid]["ledger_rows_total"]} for gid in ids},
        "slices": [], "paths": {"world": world, "meta": meta, "out": str(out), "brief": str(out / "brief.md")},
        "ledger_baseline": {"rows": len(ledger["rows"]), "bytes": ledger["bytes"]},
        "bite_input": {"path": str(bite_path), "bytes": len(raw)},
        "record_errors": errors,
    }
    for s in slices:
        sfile, pfile = out / ("slice-%s.json" % s["name"]), out / ("prompt-%s.txt" % s["name"])
        write_json(sfile, {"slice": s["name"], "agent": manifest["agent"], "ids": s["ids"],
                           "entries": [entries[g] for g in s["ids"]]})
        pfile.write_text(render_prompt(s["name"], sfile, manifest["paths"]["brief"], primer, s["ids"]), encoding="utf-8")
        manifest["slices"].append({"name": s["name"], "ids": s["ids"], "file": str(sfile), "prompt": str(pfile)})
    Path(manifest["paths"]["brief"]).write_text(render_brief(manifest), encoding="utf-8")
    write_json(manifest_path, manifest)
    print("prep: %d bite ids in %d slices; bite file %d bytes; ledger %d rows, %d bytes; records read %d of %d" % (
        len(ids), len(slices), len(raw), len(ledger["rows"]), ledger["bytes"], len(records), len(ids)))
    for gid, why in errors.items():
        print("  WARN record of %s unread: %s" % (gid, why))
    remaining = (bite.get("promote_budget") or {}).get("remaining")
    print("prep: promote budget remaining %s" % (remaining if isinstance(remaining, int) else
                                                 "unread (the bite header has no promote_budget.remaining)"))
    print("prep: window start %s; manifest %s" % (stamp, manifest_path))
    print("prep: brief %s" % manifest["paths"]["brief"])
    for s in manifest["slices"]:
        print("prep: slice %s (%d ids) prompt %s" % (s["name"], len(s["ids"]), s["prompt"]))
    return RC_OK


def render_show(record, with_description=False):
    head = "=== %s | status %s | priority %s | deferred_until %s | resolves_by %s ===\n%s" % (
        record.get("id"), record.get("status"), record.get("priority"), record.get("deferred_until"),
        record.get("resolves_by"), record.get("title"))
    parts = [head]
    fields = (("description",) if with_description else ()) + ("outcome_note", "outcome_notes", "progress_note",
                                                               "deferred_outcomes")
    for field in fields:
        val = record.get(field)
        if val in (None, "", []):
            parts.append("--- %s: (empty) ---" % field)
            continue
        text = val if isinstance(val, str) else json.dumps(val, indent=1, ensure_ascii=False)
        parts.append("--- %s (%d chars) ---\n%s" % (field, len(text), text))
    return "\n".join(parts) + "\n"


def cmd_show(args, backend=None):
    backend = backend or RealBackend()
    failed = 0
    for gid in args.goals:
        try:
            sys.stdout.write(render_show(backend.goal_record(gid), args.with_description))
        except KitError as exc:
            failed += 1
            print("=== %s: UNREAD: %s ===" % (gid, exc))
    return RC_ERROR if failed else RC_OK


def cmd_check(args, backend=None):
    manifest = load_manifest(args.manifest)
    report = lint_verdicts(manifest, load_verdicts(args.verdicts), args.partial, args.keep_min_chars)
    print_lint(report)
    return RC_OK if report["ok"] else RC_REFUSED


def latest_outcomes(sent_rows):
    out = {}
    for rec in sent_rows:
        out[rec.get("id")] = rec
    return out


def vkey(v):
    """A stable key for a normalized verdict: its id plus a content hash of the verdict class and evidence,
    so a dry run revalidates an id whose verdict was revised, but not one already validated unchanged."""
    return "%s|%s|%s" % (v["id"], v["verdict"], hashlib.sha256(v["evidence"].encode("utf-8")).hexdigest()[:16])


def dry_seen(dry_rows):
    """The set of verdict keys already validated DRY_OK in an earlier dry run, latest outcome wins."""
    seen = set()
    for rec in dry_rows:
        if rec.get("outcome") == "DRY_OK":
            k = rec.get("vkey")
            if k:
                seen.add(k)
    return seen


def cmd_apply(args, backend=None, sleep=time.sleep, clock=time.time):
    backend = backend or RealBackend()
    manifest = load_manifest(args.manifest)
    verdicts = load_verdicts(args.verdicts)
    report = lint_verdicts(manifest, verdicts, args.partial, args.keep_min_chars)
    print_lint(report)  # every run, warnings included: the dry run carries check's report
    if not report["ok"]:
        print("apply: REFUSED, nothing was sent")
        return RC_REFUSED
    out = Path(manifest["paths"]["out"])
    sent_file = out / ("dry.jsonl" if args.dry_run else "sent.jsonl")
    agent, since, source = manifest["agent"], manifest["since"], manifest.get("source") or "world"
    pooled, stores = pooled_rows(backend, since=since, agent=agent)
    landed = {r.get("goal_id") for _, r in pooled}
    history = latest_outcomes(read_jsonl(out / "sent.jsonl")[0])
    todo, held, skipped = plan_apply(verdicts, landed, history, args.resend_unknown, args.dry_run)
    already_validated = set()
    if args.dry_run:
        dry_seen_keys = dry_seen(read_jsonl(sent_file)[0])
        remaining = []
        for v in todo:
            if vkey(v) in dry_seen_keys:
                already_validated.add(v["id"])
            else:
                remaining.append(v)
        todo = remaining
    print("apply%s: %d verdicts; %d already have a ledger row since %s (skipped); %d already validated (skipped); "
          "%d held UNKNOWN; %d to send; ledger read %s" % (
              " --dry-run" if args.dry_run else "", len(verdicts), len(skipped), since, len(already_validated),
              len(held), len(todo), ", ".join("%s %d rows %d bytes" % (s["store"], s["rows"], s["bytes"]) for s in stores)))
    probe = lambda gid: probe_landed(backend, since, agent, gid)
    deadline, sends, results = clock() + args.deadline_seconds, 0, []
    for v in todo:
        if sends >= args.max_calls or clock() >= deadline:
            break
        rec = send_with_policy(backend, v, source, args.dry_run, probe, args.retries, sleep)
        append_jsonl(sent_file, rec)
        results.append(rec)
        sends += 1
        print("  %-14s %-10s %-12s rc %s in %ss" % (rec["id"], rec["verdict"], rec["outcome"], rec["attempts"][-1]["rc"], rec["attempts"][-1]["seconds"]))
    unsent = len(todo) - sends
    if args.dry_run:
        bad = [r for r in results if r["outcome"] != "DRY_OK"]
        print("apply --dry-run: %d of %d engine validations rc 0; %d not sent this call%s" % (
            len(results) - len(bad), len(results), unsent, " (run again)" if unsent else ""))
        for r in bad:
            print("  REFUSED %s: %s" % (r["id"], r["attempts"][-1]["said"]))
        return RC_REFUSED if bad else (RC_REMAINING if unsent else RC_OK)
    pooled, stores = pooled_rows(backend, since=since, agent=agent)
    states = classify({normalize_verdict(v)["id"]: normalize_verdict(v) for v in verdicts}, pooled)
    ok = sum(1 for s in states if s["state"] == "OK")
    unknown = [s["id"] for s in states if s["state"] == "MISSING" and (
        s["id"] in held or any(r["id"] == s["id"] and r["outcome"] in HOLD_OUTCOMES and r["verdict"] not in LEDGER_ONLY
                               for r in results))]
    refused = [r["id"] for r in results if r["outcome"] in ("STALE", "CAP", "INVALID", "DEFERRED")]
    broken = [s for s in states if s["state"] not in ("OK", "MISSING")]
    print("apply: %d of %d verdicts read back OK by id (%d sent this call, %d left unsent)" % (ok, len(states), sends, unsent))
    for s in broken:
        print("  %-18s %-14s %s" % (s["state"], s["id"], s["detail"]))
    if unknown:
        print("apply: UNKNOWN %s: a non-keep write timed out or confirmed only partly (rc 7) with no row yet; recheck the "
              "ledger at a later iteration boundary and resend ONLY if still absent (--resend-unknown)" % ", ".join(unknown))
    if refused:
        print("apply: the engine refused %s (stale, cap, invalid or future-deferred): change the verdicts file" % ", ".join(refused))
        for r in results:
            if r["id"] in refused:
                print("  REFUSED %s: %s" % (r["id"], r["attempts"][-1]["said"]))
    if unsent:
        print("apply: RESUME: run the same command again for the %d unsent verdict(s)" % unsent)
    write_json(out / "apply-report.json", {"at": now_stamp(), "states": states, "results": results, "held": held})
    if unknown or held:
        return RC_UNKNOWN
    if refused or broken:
        return RC_REFUSED
    return RC_OK if ok == len(states) else RC_REMAINING


def cmd_readback(args, backend=None):
    backend = backend or RealBackend()
    manifest = load_manifest(args.manifest)
    verdicts = load_verdicts(args.verdicts) if args.verdicts else None
    since, agent = args.since or manifest["since"], manifest["agent"]
    controls = run_controls()
    for c in controls:
        print("control %-42s %s (want %s, got %s)" % (c["name"], "fired" if c["fired"] else "DID NOT FIRE", c["want"], c["got"]))
    if not all(c["fired"] for c in controls):
        print("readback: REFUSED, a control did not fire: no count below this line may be believed")
        return RC_REFUSED
    whole = backend.world_ledger()
    known = [g for g, e in (manifest.get("entries") or {}).items() if (e.get("ledger_rows_total") or 0) > 0]
    seen_ids = {r.get("goal_id") for r in whole["rows"]}
    if known and not any(g in seen_ids for g in known):
        print("readback: REFUSED, the ledger lookup returned none of the %d ids known to hold rows" % len(known))
        return RC_REFUSED
    print("control lookup: %d of %d ids known to hold rows were found in %d whole-ledger rows" % (
        sum(1 for g in known if g in seen_ids), len(known), len(whole["rows"])))
    pooled, stores = pooled_rows(backend, since=since, agent=agent)
    expected = ({n["id"]: n for n in map(normalize_verdict, verdicts)} if verdicts is not None
                else {g: None for g in manifest["bite_ids"]})
    if not expected:
        print("readback: REFUSED, the verdicts file names no ids: a readback of nothing is not a pass")
        return RC_REFUSED
    goal_status = None
    if not args.no_goal_read:
        def goal_status(gid):
            return backend.goal_record(gid).get("status")
    states = classify(expected, pooled, goal_status)
    for s in stores:
        print("store %-16s %5d rows since %s, %d bytes read" % (s["store"], s["rows"], since, s["bytes"]))
    bite = set(manifest["bite_ids"])
    in_bite = [r for _, r in pooled if r.get("goal_id") in bite]
    outside = sorted({str(r.get("goal_id")) for _, r in pooled if r.get("goal_id") not in bite})
    named = outside[:OUTSIDE_NAMED] + (["+%d more" % (len(outside) - OUTSIDE_NAMED)] if len(outside) > OUTSIDE_NAMED else [])
    print("window rows by %s: %d in the bite, %d in all (%d outside it%s)" % (
        agent, len(in_bite), len(pooled), len(pooled) - len(in_bite), ": " + ", ".join(named) if named else ""))
    empty_keeps = sorted(r.get("goal_id") for _, r in pooled if r.get("verdict") == "keep" and not note_of(r).strip())
    print("empty keep notes in the window: %d%s" % (len(empty_keeps), " (%s)" % ", ".join(empty_keeps) if empty_keeps else ""))
    kinds = [s["state"] for s in states]
    ok, missing, duplicate = (kinds.count(k) for k in ("OK", "MISSING", "DUPLICATE"))
    for s in states:
        if s["state"] != "OK":
            print("  %-18s %-14s %s" % (s["state"], s["id"], s["detail"]))
    print("readback: %d of %d expected ids OK (one row each, content compared by key)" % (ok, len(states)))
    result = {"ok": ok, "missing": missing, "duplicate": duplicate, "mismatch": len(states) - ok - missing - duplicate,
              "expected": len(states), "rows": len(pooled), "bytes": sum(s["bytes"] for s in stores)}
    print(result_line(result))
    write_json(Path(manifest["paths"]["out"]) / "readback-report.json", {"at": now_stamp(), "since": since, "states": states, "result": result,
                                                                          "outside": outside, "empty_keeps": empty_keeps, "stores": stores})
    problem = log_features(backend, manifest, expected, states, pooled)
    if problem:
        print("groom-kit: features NOT LOGGED (%s); the readback above stands: report it, never re-run apply" % problem,
              file=sys.stderr)
    return RC_OK if ok == len(states) and not empty_keeps else RC_REFUSED


# --- the close: summary file and experience record ---------------------------------------------------

FILL = "<fill"
SCRATCH_DIR = re.compile(r"(^|/)agents/[^/]+/temp/scratch/")
EXP_ID = re.compile(r"^exp-[a-z0-9._-]+$")  # the daemon's ID_RE (mind_api experience_write.py)
ROW_NUM = re.compile(r"^[ \t>*#-]*OUTCOME[ \t]+(\d+)\b", re.M)  # the row head closure_evidence.ROW_RE reads
SENTINEL = "force_experience_archival"


def result_line(result):
    """The readback's last line; close-file copies it from the report with this same function."""
    return "RESULT " + " ".join("%s=%d" % kv for kv in result.items())


def close_label(goal, firing):
    return "%s-F%d-CLOSE" % (goal.upper().replace("-", ""), firing)


def goal_outcomes(backend, goal):
    outcomes = ((backend.goal_record(goal).get("verification") or {}).get("outcomes")) or []
    if not outcomes:
        raise KitError(RC_ERROR, "%s has no verification.outcomes: nothing for the close rows to answer" % goal)
    return [o if isinstance(o, str) else json.dumps(o, ensure_ascii=False) for o in outcomes]


def render_close(label, n_outcomes, result):
    rows = ["OUTCOME %d: %s: MET - the measured value. Source: where it was read | NOT MET - what is missing; "
            "deferred to <live goal id>>" % (i, FILL) for i in range(1, n_outcomes + 1)]
    return "\n\n".join(["%s: %s: the closure paragraph, what this firing did and found>" % (label, FILL)]
                       + rows + [result_line(result)]) + "\n"


def close_problems(text, label, n_outcomes, result):
    """What keeps a filled summary file from the close: a stub left, the label, a row, the RESULT line."""
    problems = []
    stubs = text.count(FILL)
    if stubs:
        problems.append("%d stub(s) still hold %s...>" % (stubs, FILL))
    if not text.lstrip().startswith(label):
        problems.append("the file does not open with %s" % label)
    numbers = {int(n) for n in ROW_NUM.findall(text)}
    missing = [n for n in range(1, n_outcomes + 1) if n not in numbers]
    if missing:
        problems.append("no OUTCOME row for outcome(s) %s" % ", ".join(map(str, missing)))
    if result_line(result) not in text.splitlines():
        problems.append("the readback line `%s` is missing or changed" % result_line(result))
    return problems


def cmd_close_file(args, backend=None):
    backend = backend or RealBackend()
    manifest = load_manifest(args.manifest)
    if args.firing < 1:
        raise KitError(RC_ERROR, "--firing must be a positive firing number")
    report_path = Path(manifest["paths"]["out"]) / "readback-report.json"
    if not report_path.exists():
        raise KitError(RC_ERROR, "no %s: run readback first; the RESULT line is copied from it" % report_path)
    result = load_json(report_path, "readback report").get("result")
    if not isinstance(result, dict) or not result:
        raise KitError(RC_ERROR, "%s holds no result: run readback again" % report_path)
    out = Path(args.out)
    refuse_bad_out(out)
    label, outcomes = close_label(args.goal, args.firing), goal_outcomes(backend, args.goal)
    if result.get("ok") != result.get("expected"):
        print("close-file: WARN the readback was not clean: %s" % result_line(result))
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_close(label, len(outcomes), result), encoding="utf-8")
        print("close-file: wrote %s with %d OUTCOME stub(s) and the readback RESULT line" % (out, len(outcomes)))
        for i, text in enumerate(outcomes, 1):
            print("  OUTCOME %d answers: %s" % (i, norm(text)))
        print("close-file: fill every %s...> stub, then run the same command again" % FILL)
        return RC_REMAINING
    problems = close_problems(out.read_text(encoding="utf-8"), label, len(outcomes), result)
    if problems:
        for prob in problems:
            print("  PROBLEM %s" % prob)
        unfilled = any(FILL in prob for prob in problems)
        print("close-file: %s" % ("fill the stubs, then run the same command again" if unfilled else "REFUSED, fix the file"))
        return RC_REMAINING if unfilled else RC_REFUSED
    source = manifest.get("source") or "world"
    r = backend.run_script("verify-preflight.sh", ["--goal", args.goal, "--source", source, "--summary-file", str(out)])
    sys.stdout.write(r["stdout"])
    if r["rc"] != 0:
        sys.stdout.write(r["stderr"])
        print("close-file: REFUSED, verify-preflight.sh exited %s: fix what it names, then run the same command again" % r["rc"])
        return RC_REFUSED
    print("close-file: PASS, %s is ready for the close's --summary" % out)
    return RC_OK


def archive_ids(goal, firing):
    """(slug, record id), built once: the three places the hand-built close typed the id read this pair."""
    if firing < 1:
        raise KitError(RC_ERROR, "--firing must be a positive firing number")
    slug = "groom-firing-%d" % firing
    rid = "exp-%s-%s" % (goal, slug)
    if not EXP_ID.match(rid):
        raise KitError(RC_ERROR, "%s is not an experience id the daemon accepts (%s)" % (rid, EXP_ID.pattern))
    return slug, rid


def check_trace(trace):
    """Refuse a trace the archive must not consume: outside the scratch dir, missing, empty or not .md."""
    refuse_bad_out(trace)
    text = str(trace).replace("\\", "/")
    if not SCRATCH_DIR.search(text):
        raise KitError(RC_ERROR, "--trace-file %s is outside agents/<agent>/temp/scratch/: the archive consumes "
                                 "the trace, so it takes only a file written for it" % trace)
    path = Path(trace)
    if path.suffix != ".md" or not path.is_file() or path.stat().st_size == 0:
        raise KitError(RC_ERROR, "--trace-file %s must be a non-empty .md file" % trace)
    return path


def check_anchors(path):
    doc = load_json(path, "anchors file")
    anchors = doc.get("verbatim_anchors") if isinstance(doc, dict) else None
    if not anchors or not all(isinstance(a, dict) and str(a.get("key") or "").strip()
                              and str(a.get("content") or "").strip() for a in anchors):
        raise KitError(RC_ERROR, "anchors file %s must be {\"verbatim_anchors\": [{\"key\": .., \"content\": ..}]}, "
                                 "every key and content non-empty" % path)
    return json.dumps(doc, ensure_ascii=True)


def read_record(backend, rid):
    """'present' | 'absent' | 'unread': an absence is believed only from the daemon's own not_found."""
    r = backend.run_script("experience-read.sh", ["--id", rid])
    text = "%s\n%s" % (r["stdout"], r["stderr"])
    if r["rc"] == 0 and rid in r["stdout"]:
        return "present", r
    if r["rc"] not in (0, None) and "not_found" in text:
        return "absent", r
    return "unread", r


def guarded_clear(backend, rid):
    r = backend.run_script("sentinel-clear-guarded.sh", [
        "--slot", SENTINEL, "--verify", "bash core/scripts/experience-read.sh --id %s" % rid, "--expect", rid, "--", "true"])
    if r["rc"] != 0:
        sys.stdout.write(r["stdout"] + r["stderr"])
        print("archive: REFUSED, the guarded clear exited %s: %s is still set. The record %s exists: run the "
              "same command with --resume to clear against it" % (r["rc"], SENTINEL, rid))
        return RC_REFUSED
    print("archive: %s cleared against %s" % (SENTINEL, rid))
    return RC_OK


def cmd_archive(args, backend=None):
    backend = backend or RealBackend()
    slug, rid = archive_ids(args.goal, args.firing)
    if not args.resume:
        missing = [f for f, v in (("--trace-file", args.trace_file), ("--anchors-file", args.anchors_file),
                                  ("--summary", args.summary)) if not str(v or "").strip()]
        if missing:
            raise KitError(RC_ERROR, "archive needs %s (only --resume runs without them)" % ", ".join(missing))
        if "\n" in args.summary:
            raise KitError(RC_ERROR, "--summary is one line")
        trace, anchors = check_trace(args.trace_file), check_anchors(args.anchors_file)
    state, r = read_record(backend, rid)
    if state == "unread":
        raise KitError(RC_ERROR, "experience-read.sh --id %s could not say whether the record exists (rc %s): nothing "
                                 "was archived, consumed or cleared" % (rid, r["rc"]))
    if args.resume:
        if state != "present":
            print("archive: REFUSED, --resume found no record %s: archive it first" % rid)
            return RC_REFUSED
        print("archive: %s exists; clearing against it (nothing archived, no trace touched)" % rid)
        return guarded_clear(backend, rid)
    if state == "present":
        print("archive: REFUSED, %s already exists: if it is this firing's record, run the same command with "
              "--resume; nothing was archived, consumed or cleared" % rid)
        return RC_REFUSED
    copy = trace.with_name(trace.stem + ".archive-copy" + trace.suffix)
    copy.write_bytes(trace.read_bytes())    # the daemon consumes the file it is given: give it a copy
    a = backend.run_script("experience-archive-goal.sh", ["--goal", args.goal, "--skill-slug", slug, "--category",
                                                         args.category, "--summary", args.summary, "--trace-file", str(copy)],
                           stdin=anchors)
    try:
        rec = json.loads(a["stdout"])
        got = rec.get("id") if isinstance(rec, dict) else None
    except ValueError:                      # a stray line beside the record: the record's first key is its id
        found = re.search(r'"id":\s*"(exp-[a-z0-9._-]+)"', a["stdout"])
        got = found.group(1) if found else None
    if copy.exists():
        copy.unlink()
    if a["rc"] != 0 or not got or not EXP_ID.match(str(got)):
        sys.stdout.write(a["stdout"][-600:] + a["stderr"][-600:])
        print("archive: REFUSED, experience-archive-goal.sh exited %s and printed %s; the trace %s and %s are untouched. "
              "Read experience-read.sh --id %s: present means run again with --resume" % (
                  a["rc"], "record %s" % got if got else "no record id", trace, SENTINEL, rid))
        return RC_REFUSED
    if got != rid:
        print("archive: WARN the daemon stored the record as %s, not %s (the id was taken)" % (got, rid))
    state, r = read_record(backend, got)
    if state != "present":
        print("archive: REFUSED, %s did not read back (%s, rc %s); the trace %s and %s are untouched" % (
            got, state, r["rc"], trace, SENTINEL))
        return RC_REFUSED
    trace.unlink()
    print("archive: %s written and read back; trace %s removed" % (got, trace))
    return guarded_clear(backend, got)


def close_controls():
    """Must-fail arms for close-file and archive, on fakes and a temporary directory, never a store."""
    import contextlib
    import io
    import os
    import tempfile

    class Fake(Backend):
        def __init__(self):
            self.calls = []

        def goal_record(self, goal_id):
            return {"id": goal_id, "verification": {"outcomes": ["one"]}}

        def run_script(self, name, args, stdin=None, timeout=300):
            self.calls.append(name)
            if name == "experience-archive-goal.sh":
                return {"rc": 0, "stdout": json.dumps({"id": "exp-g-1-1-groom-firing-1"}), "stderr": ""}
            if name == "experience-read.sh":          # the record never lands: every read is the daemon's not_found
                return {"rc": 1, "stdout": "", "stderr": '{"error": "not_found"}'}
            return {"rc": 0, "stdout": "", "stderr": ""}

    def rc_of(fn):
        try:
            return fn()
        except KitError as exc:
            return exc.rc

    arms = []
    with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
        here = os.getcwd()
        os.chdir(tmp)                           # relative paths: a temporary dir is never refused as harness scratch
        try:
            Path("kit").mkdir()
            write_json("kit/manifest.json", {"agent": "ctl", "since": "x", "bite_ids": [], "paths": {"out": "kit"}})
            args = argparse.Namespace(manifest="kit/manifest.json", goal="g-1-1", firing=1, out="close.txt")
            arms.append(("close-file with no report exits 1", RC_ERROR, rc_of(lambda: cmd_close_file(args, Fake()))))
            Path("agents/ctl/temp/scratch/s").mkdir(parents=True)
            trace = Path("agents/ctl/temp/scratch/s/trace.md")
            trace.write_text("a trace\n")
            write_json("anchors.json", {"verbatim_anchors": [{"key": "k", "content": "c"}]})
            fake = Fake()
            args = argparse.Namespace(goal="g-1-1", firing=1, trace_file=str(trace), anchors_file="anchors.json",
                                      summary="one line", category="framework-architecture", resume=False)
            rc = rc_of(lambda: cmd_archive(args, fake))
            kept = trace.exists() and "sentinel-clear-guarded.sh" not in fake.calls
            arms.append(("archive with no read-back keeps trace", "%d kept" % RC_REFUSED,
                         "%s %s" % (rc, "kept" if kept else "CONSUMED")))
            args.trace_file = "notes/trace.md"
            arms.append(("archive refuses a trace outside scratch", RC_ERROR, rc_of(lambda: cmd_archive(args, Fake()))))
        finally:
            os.chdir(here)
    return [{"name": n, "want": w, "got": g, "fired": w == g} for n, w, g in arms]


def cmd_selftest(args, backend=None):
    controls = run_controls() + close_controls()
    for c in controls:
        print("%-42s %s (want %s, got %s)" % (c["name"], "fired" if c["fired"] else "DID NOT FIRE", c["want"], c["got"]))
    dead = [c["name"] for c in controls if not c["fired"]]
    print("selftest: %d of %d arms as expected" % (len(controls) - len(dead), len(controls)))
    return RC_OK if not dead else RC_REFUSED


def build_parser():
    p = argparse.ArgumentParser(prog="groom-kit.sh", description="delegate prep, verdict runner and ledger read-back for one grooming bite")
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("prep", help="slices, brief, prompts and manifest from groom-bite.sh output")
    src = pr.add_mutually_exclusive_group(required=True)
    src.add_argument("--bite", help="the file groom-bite.sh output was saved to")
    src.add_argument("--from-engine", action="store_true", help="run groom-bite.sh and save its output as <out>/bite.json")
    pr.add_argument("--out", required=True, help="an agents/<agent>/temp/scratch/<session>/<name>/ directory")
    pr.add_argument("--per-slice", type=int, default=5)
    pr.add_argument("--keep-last", type=int, default=3, help="previous non-empty ledger notes carried per id")
    pr.add_argument("--force", action="store_true")
    sh = sub.add_parser("show", help="print the three note fields of goals whole")
    sh.add_argument("goals", nargs="+")
    sh.add_argument("--with-description", action="store_true")
    for name, helptext in (("check", "lint a verdicts file"), ("apply", "send the verdicts, one send per id")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("--manifest", required=True)
        sp.add_argument("--verdicts", required=True)
        sp.add_argument("--partial", action="store_true", help="a deliberate subset of the bite")
        sp.add_argument("--keep-min-chars", type=int, default=40)
        if name == "apply":
            sp.add_argument("--dry-run", action="store_true")
            sp.add_argument("--max-calls", type=int, default=12)
            sp.add_argument("--deadline-seconds", type=int, default=100)
            sp.add_argument("--retries", type=int, default=1)
            sp.add_argument("--resend-unknown", action="store_true")
    rb = sub.add_parser("readback", help="read the ledgers back by id and prove the read")
    rb.add_argument("--manifest", required=True)
    rb.add_argument("--verdicts")
    rb.add_argument("--since")
    rb.add_argument("--partial", action="store_true", help="a deliberate subset of the bite")
    rb.add_argument("--no-goal-read", action="store_true", help="skip the per-goal status read for non-keep verdicts")
    cf = sub.add_parser("close-file", help="the close's summary file: stubs, then the filled-file check and verify-preflight")
    cf.add_argument("--manifest", required=True)
    cf.add_argument("--goal", required=True, help="the recurring goal the firing closes, such as g-353-179")
    cf.add_argument("--firing", required=True, type=int)
    cf.add_argument("--out", required=True, help="the summary file the close's --summary reads")
    ar = sub.add_parser("archive", help="the experience record, read back before the trace is removed and the sentinel cleared")
    ar.add_argument("--goal", required=True)
    ar.add_argument("--firing", required=True, type=int)
    ar.add_argument("--trace-file", help="a new .md under agents/<agent>/temp/scratch/")
    ar.add_argument("--anchors-file", help='{"verbatim_anchors": [{"key": .., "content": ..}]}')
    ar.add_argument("--summary", help="one line")
    ar.add_argument("--category", default="framework-architecture")
    ar.add_argument("--resume", action="store_true", help="the record already landed: verify it and clear the sentinel")
    sub.add_parser("selftest", help="run the must-fail controls")
    return p


COMMANDS = {"prep": cmd_prep, "show": cmd_show, "check": cmd_check, "apply": cmd_apply,
            "readback": cmd_readback, "close-file": cmd_close_file, "archive": cmd_archive, "selftest": cmd_selftest}


def main(argv=None, backend=None):
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.cmd](args, backend)
    except KitError as exc:
        print("groom-kit: %s" % exc, file=sys.stderr)
        return exc.rc


if __name__ == "__main__":
    sys.exit(main())
