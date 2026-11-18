#!/usr/bin/env python3
"""pending-questions-migrate — retire a pending-questions.yaml: each open question becomes a goal.

g-115-13149 u5. The owner ruled (2026-10-23) that a question for the owner is a goal, with no
second track. pending-questions-add.sh files goals now, but the entries already sitting in
session/pending-questions.yaml are a per-box, per-agent store no other box can see. This is the one
step that moves them, and from here on it is the only code that writes that file.

For each entry of the YAML (any container shape):

  pending          filed as a user-participant goal through pending-questions-add.sh (the one
                   filing path), unless a goal already carries origin_signal
                   pending_question:<id>. The entry is then flipped to ``superseded`` with
                   ``migrated_to_goal`` naming the goal. The flip is what makes the sweep, the
                   all-blocked scan and every direct YAML reader stop treating it as open; the
                   reader, the defer join and the blocked-signal check already let the goal win
                   on a shared id.
  answered /       the closer's states, which still owed the sweep a canonicalising pass. They
  agent_answered   become ``resolved`` here: the transition the sweep's --apply-cleanup used to
                   perform (u6 removes that writer).
  anything else    left alone and counted (resolved, retired, ... are settled; an unknown status
                   is reported, never guessed at).

Identity is the question id (origin_signal pending_question:<id>), so a second run finds the goal
the first one filed and files nothing: the step is idempotent and safe to run from every box and
every agent.

Order matters. Goals are filed first, then READ BACK from the goal store, and only an entry whose
goal is seen there is flipped. An entry that could not be filed or verified stays ``pending`` and is
named in ``problems``, so the next run retries it. A goal store that cannot be read stops the run
before anything is written: "no goal carries this id" read off a dead store would file a duplicate of
a live question. The flip re-checks each entry under the file lock and skips one that changed since
the plan was made (a question answered in the meantime keeps its answer).

The aspiration a goal is filed under is the one its entry names (source_goal / goal_id / goal), else
the first goal id in its context, question text or id (g-NNN-xx -> asp-NNN; a timestamp-style id such
as g-20261023-203339 names no aspiration), else --default-aspiration. With none of these the entry is
``needs_aspiration`` and stays pending.

The flip is in place, never a delete, so every field of the old entry stays on disk. The original
filing date is written into the goal's CONTEXT because the goal's created_at is the moment of
migration.

Without --apply the run only plans (the always-run battery's dry-run contract); --apply files and flips.
--all-agents is an operator tool: run it only once every agent reads goals as well as the file, because
a flipped entry is invisible to a reader that has not learned to list the goal that replaced it.

Exit: 0 every pending entry handled (filed or already carried) · 1 an entry stayed behind (see
``problems``) · 2 input error · 4 goal store unreadable · 5 YAML read, write or verify failed.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    import yaml  # type: ignore
except ImportError:
    print(json.dumps({"error": "pyyaml_missing"}))
    sys.exit(2)

import _pending_question_goal as pqg  # type: ignore
from _pending_question_status import CLOSED_STATUSES, TRANSITION_PENDING, normalize  # type: ignore
from _runtime_bash import bash_cmd  # type: ignore
from storage_backend import get_backend, note_swallowed_backend_error  # type: ignore

# Lock-step with the id check in pending-questions-add.sh (the id becomes origin_signal).
ID_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")
# g-NNN-xx names aspiration asp-NNN. Up to 5 digits: g-20261023-203339 is a timestamp, not a goal.
GOAL_ID = re.compile(r"\bg-(\d{1,5})-\d+\b")
FILED = re.compile(r"filed (g-\S+) \((asp-\d+)\) for ")
NO_DEFAULT = "(none was recorded in the legacy entry)"


def flatten(data):
    """The entry dicts of one pending-questions.yaml, across its container shapes.

    Shape A {questions: [...]}, B [{questions: [...]}], C [{id: ...}] and mixed B+C. The dicts
    returned ARE the ones held in ``data``, so a caller can mutate them and dump ``data`` back.
    Lock-step copy of the reader's flatten (pending-questions-read.sh::_read_one); a test pins them together.
    """
    out = []
    if isinstance(data, dict):
        out = [e for e in (data.get("questions") or []) if isinstance(e, dict)]
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                if "questions" in item and isinstance(item["questions"], list):
                    out.extend(e for e in item["questions"] if isinstance(e, dict))
                elif "id" in item:
                    out.append(item)
    return out


def classify(entry):
    """no_id | pending | answered | closed | unknown_status."""
    if not str(entry.get("id") or "").strip():
        return "no_id"
    status = normalize(entry.get("status")) or "pending"  # a missing status reads as pending
    if status == "pending":
        return "pending"
    if status in TRANSITION_PENDING:
        return "answered"
    if status in CLOSED_STATUSES:
        return "closed"
    return "unknown_status"


def derive_aspiration(entry):
    """asp-NNN from the first goal id the entry names, else ""."""
    for key in ("source_goal", "goal_id", "goal", "context", "question", "id"):
        m = GOAL_ID.search(str(entry.get(key) or ""))
        if m:
            return "asp-" + m.group(1)
    return ""


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")  # naive UTC (TZ=UTC)


def read_carriers():
    """({question id: (goal id, question status)}, error). The open carrier wins a shared id."""
    rows, err = pqg.fetch_question_goals()
    if err:
        return None, err
    status = pqg.status_map(rows)
    goal_of = {}
    for g in rows:
        q = pqg.question_id(g)
        if q and pqg.question_status(g.get("status")) == status.get(q):
            goal_of.setdefault(q, g.get("goal_id") or g.get("id") or "")
    return {q: (goal_of.get(q, ""), s) for q, s in status.items()}, ""


def _context(entry, agent):
    base = entry.get("context")
    if base and not isinstance(base, str):
        base = json.dumps(base, ensure_ascii=False, default=str)
    base = str(base or "").strip()
    when = entry.get("created") or entry.get("created_at") or entry.get("date") or ""
    note = "Migrated from %s's pending-questions.yaml (g-115-13149)%s." % (
        agent, "; first filed " + str(when) if when else "")
    return base + "\n\n" + note if base else note


def _run_add(argv, env):
    """Run pending-questions-add.sh. Returns (rc, stdout, stderr). Tests replace this."""
    r = subprocess.run(bash_cmd((HERE / "pending-questions-add.sh").as_posix(), *argv),
                       env=env, capture_output=True, text=True, timeout=180)
    return r.returncode, r.stdout, r.stderr


def file_goal(entry, agent, aspiration):
    """File one entry through the writer. Returns (goal id, ""), or ("", why)."""
    argv = ["--id", str(entry["id"]).strip(),
            "--question", str(entry.get("question") or entry.get("text") or "").strip(),
            "--default-action", str(entry.get("default_action") or "").strip() or NO_DEFAULT,
            "--context", _context(entry, agent),
            "--aspiration", aspiration]
    priority = str(entry.get("priority") or "").strip().upper()
    if priority in ("HIGH", "MEDIUM", "LOW"):
        argv += ["--priority", priority]
    kind = str(entry.get("type") or entry.get("category") or "").strip()
    if kind:
        argv += ["--type", kind]
    env = dict(os.environ)
    env["MIND_AGENT"] = agent          # filed_by_agent is the entry's owner, not the migrating agent
    env["PENDING_QUESTIONS_ADD_MIGRATION"] = "1"  # converts an entry, decides nothing: exempt from the acted-on refusal
    env.pop("MIND_GOAL_ID", None)      # the goal in flight did not raise this question
    source = str(entry.get("source_goal") or "").strip()
    if GOAL_ID.fullmatch(source):
        env["MIND_GOAL_ID"] = source   # becomes the goal's RAISED WHILE EXECUTING line
    rc, out, err = _run_add(argv, env)
    m = FILED.search(out or "")
    if rc == 0 and m:
        return m.group(1), ""
    why = (err or out or "no output").strip().splitlines()
    return "", ("duplicate: " if rc == 2 and "duplicate" in (err or "").lower() else "") + (why[-1] if why else "")[:300]


def _read(be, path):
    try:
        return be.read_text(path), ""
    except FileNotFoundError:
        return None, ""
    except Exception as e:  # noqa: BLE001
        return None, "%s: %s" % (type(e).__name__, e)


def _flip_cycle(be, path, flips):
    doc = yaml.safe_load(be.read_text(path))
    applied = []
    for e in flatten(doc):
        want = flips.get(str(e.get("id") or "").strip())
        if want and classify(e) == want[0]:  # unchanged since the plan; an answered question keeps its answer
            e.update(want[1])
            applied.append(str(e["id"]).strip())
    if not applied:
        return [], "", 0
    be.write_text(path, yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False))
    back = {str(x.get("id") or "").strip(): x for x in flatten(yaml.safe_load(be.read_text(path)))}
    bad = [q for q in applied if normalize(back.get(q, {}).get("status")) != flips[q][1]["status"]]
    if bad:
        return [], "read-back did not show the new status for " + ", ".join(bad), 5
    return applied, "", 0


def flip(be, path, flips):
    """Apply {id: (expected class, fields)} under the file lock. Returns (applied ids, error, rc)."""
    lock = path.with_suffix(".lock")  # a DERIVED path: the lock must not create or unlink the file it guards
    try:
        be.acquire_lock(lock, timeout=15)
    except Exception as e:  # noqa: BLE001
        return [], "lock_failed: %s: %s" % (type(e).__name__, e), 5
    try:
        for attempt in range(2):  # one retry on an If-Match conflict; () matches nothing on LocalBackend
            try:
                return _flip_cycle(be, path, flips)
            except be.conflict_error:
                if attempt >= 1:
                    return [], "conflict: object changed under lock after retry", 5
                try:
                    be.refresh(path)
                except Exception as e:  # noqa: BLE001
                    # fail-open by design; the failure is REPORTED, never raised (). The helper is
                    # imported with get_backend above, so it is bound whenever `be` exists.
                    note_swallowed_backend_error("refresh", path, e)
    except Exception as e:  # noqa: BLE001
        return [], "%s: %s" % (type(e).__name__, e), 5
    finally:
        try:
            be.release_lock(lock)
        except Exception as e:  # noqa: BLE001
            print("warning: release_lock failed: %s: %s" % (type(e).__name__, e), file=sys.stderr)
    return [], "", 0


def migrate_file(agent, path, default_aspiration="", dry_run=False):
    """Migrate ONE file. Returns (result dict, exit code)."""
    counts = {k: 0 for k in ("pending", "answered", "closed", "unknown_status", "no_id", "filed",
                             "already_carried", "discharged", "flipped")}
    res = {"agent": agent, "path": str(path), "counts": counts, "filed": [], "problems": []}
    be = get_backend()
    raw, err = _read(be, path)
    if err:
        res["error"] = err
        return res, 5
    if raw is None:
        res["file"] = "absent"
        return res, 0
    try:
        entries = flatten(yaml.safe_load(raw))
    except Exception as e:  # noqa: BLE001
        res["error"] = "yaml_error: %s: %s" % (type(e).__name__, e)
        return res, 5
    kinds = [(e, classify(e)) for e in entries]
    for _, k in kinds:
        counts[k] += 1
    now = _now()
    flips = {}
    problems = res["problems"]

    def problem(entry, kind, detail=""):
        problems.append({"id": str(entry.get("id") or "").strip(), "problem": kind, "detail": detail})

    for e, k in kinds:
        if k == "answered":
            flips[str(e["id"]).strip()] = ("answered", {
                "status": "resolved",
                "resolved_at": e.get("resolved_at") or now,
                "resolution": e.get("resolution") or
                "canonicalised answered -> resolved by pending-questions-migrate (g-115-13149 u5)"})
        elif k == "unknown_status":
            problem(e, "unknown_status", str(e.get("status")))
        elif k == "no_id":
            problem(e, "no_id", "an entry with no id cannot become a goal")

    carriers = {}
    if counts["pending"]:
        carriers, err = read_carriers()
        if err:
            res["error"] = err
            res["problems"] = []
            return res, 4  # nothing was written: a dead goal store cannot license "no goal carries this id"
    migrated = {}   # id -> filed goal id, awaiting the read-back
    for e, k in kinds:
        if k != "pending":
            continue
        qid = str(e["id"]).strip()
        if not ID_OK.fullmatch(qid):
            problem(e, "bad_id", "not a valid origin_signal suffix")
        elif qid in carriers:
            gid, st = carriers[qid]
            if st == "pending":
                counts["already_carried"] += 1
                flips[qid] = ("pending", _migrated(gid, now))
            else:
                problem(e, "carrier_terminal", "goal %s carrying this id is %s; decide by hand" % (gid, st))
        elif not str(e.get("question") or e.get("text") or "").strip():
            problem(e, "no_question", "")
        else:
            aspiration = derive_aspiration(e) or default_aspiration
            if not aspiration:
                problem(e, "needs_aspiration", "no goal id in the entry; pass --default-aspiration")
            elif dry_run:
                res["filed"].append({"id": qid, "goal": "", "aspiration": aspiration, "dry_run": True})
            else:
                gid, why = file_goal(e, agent, aspiration)
                if gid:
                    migrated[qid] = gid
                    res["filed"].append({"id": qid, "goal": gid, "aspiration": aspiration})
                else:
                    problem(e, "file_failed", why)
    if migrated:
        seen, err = read_carriers()  # the independent read-back: the write echo is not evidence
        for qid, gid in migrated.items():
            if seen is not None and seen.get(qid) == (gid, "pending"):
                counts["filed"] += 1
                flips[qid] = ("pending", _migrated(gid, now))
            else:
                problems.append({"id": qid, "problem": "verify_failed",
                                 "detail": err or "goal %s not seen carrying the id" % gid})
    counts["discharged"] = sum(1 for v in flips.values() if v[0] == "answered")
    if flips and not dry_run:
        applied, err, rc = flip(be, path, flips)
        counts["flipped"] = len(applied)
        if err:
            res["error"] = err
            return res, rc
        for qid in flips:
            if qid not in applied:
                problems.append({"id": qid, "problem": "changed_under_lock", "detail": "left as found"})
    if dry_run:
        res["dry_run"] = True
    return res, (1 if problems else 0)


def _migrated(goal_id, now):
    return {"status": "superseded", "migrated_to_goal": goal_id, "resolved_at": now,
            "resolution": "Migrated to goal %s (g-115-13149 u5): a question for the owner is a goal." % goal_id}


def _agent_files():
    from _paths import agents_root  # type: ignore
    root = Path(agents_root())
    return [(d.name, d / "session" / "pending-questions.yaml") for d in sorted(root.iterdir())
            if d.is_dir() and (d / "session" / "pending-questions.yaml").exists()]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Move every open entry of a pending-questions.yaml into "
                                 "the goal store (a question for the owner is a goal).")
    ap.add_argument("--agent", help="agent whose file to migrate (default: MIND_AGENT)")
    ap.add_argument("--all-agents", action="store_true", help="every agent dir that has the file")
    ap.add_argument("--pq-path", help="explicit YAML path (test hook); the owner comes from --agent or MIND_AGENT")
    ap.add_argument("--default-aspiration", default="", help="asp-NNN for an entry that names no goal")
    ap.add_argument("--apply", action="store_true",
                    help="file the goals and flip the entries; without it the run only plans")
    args = ap.parse_args(argv)
    if args.default_aspiration and not re.fullmatch(r"asp-\d+", args.default_aspiration):
        print(json.dumps({"error": "--default-aspiration must look like asp-NNN"}))
        return 2
    if args.all_agents and (args.pq_path or args.agent):
        print(json.dumps({"error": "--all-agents excludes --agent and --pq-path"}))
        return 2
    if args.all_agents:
        files = _agent_files()
    else:
        agent = args.agent or os.environ.get("MIND_AGENT", "").strip()
        if not agent:
            print(json.dumps({"error": "need --agent, --all-agents or a bound MIND_AGENT"}))
            return 2
        if args.pq_path:
            files = [(agent, Path(args.pq_path).resolve())]
        else:
            from _paths import agent_dir  # type: ignore
            files = [(agent, Path(agent_dir(agent)) / "session" / "pending-questions.yaml")]
    results, worst = [], 0
    for agent, path in files:
        res, rc = migrate_file(agent, path, args.default_aspiration, not args.apply)
        results.append(res)
        worst = max(worst, rc)
    totals = {}
    for r in results:
        for k, v in r["counts"].items():
            totals[k] = totals.get(k, 0) + v
    problems = [dict(p, agent=r["agent"]) for r in results for p in r["problems"]]
    # filed / left_behind / problems sit at the top level because the always-run battery reads findings there
    print(json.dumps({"filed": totals.get("filed", 0), "left_behind": len(problems), "problems": problems,
                      "totals": totals, "results": results, "dry_run": not args.apply}, ensure_ascii=False))
    return worst


if __name__ == "__main__":
    sys.exit(main())
