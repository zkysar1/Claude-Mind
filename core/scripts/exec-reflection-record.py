#!/usr/bin/env python3
"""exec-reflection-record — execution reflection Steps 4 and 5 in one call.

reflect-modes/outcome-execution.md Step 4 had the model write
agents/<agent>/experience/exp-exec-<goal>.md from a fixed template (front
matter, then Signals / Pattern Signature / Contradiction Detection / Goals
Created / Key Takeaway) and pipe a hand-built body to experience-add.sh, the
file FIRST (the daemon refuses a content_path that does not exist yet or sits
under temp/). Step 5 had it append a templated block to the day's journal .md
and pick journal-merge.sh or journal-add.sh by hand, bypassing journal-append.sh,
the journal's single writer (session resolution, guard-422 index-first order).

  echo '<json>' | exec-reflection-record.sh --goal <id> [--no-experience] [--dry-run]
    json: {"title", "category", "signals": [...], "pattern", "contradiction",
           "goals_created": [...], "takeaway", "tree_nodes_related": [...]?}

  1. Renders the Step 4 template to agents/<agent>/experience/exp-exec-<goal>.md.
     An existing file is never overwritten: it is reported and steps 1-2 are skipped.
     --no-experience (no learning in Steps 1-3) skips steps 1-2 and journals
     "Experience: none — no learning occurred"; only title is then required.
  2. experience-add.sh with {id, type: execution_reflection, category, summary,
     goal_id, content_path[, tree_nodes_related]}.
  3. journal-append.sh --goal <goal> --outcome-class deep --entry-kind reflection
     --summary "Execution reflection: <title>", with one --line each for Signals,
     Pattern, Contradiction, Goals created and Experience.

Prints `exec-reflection: <id> archived|kept|FAILED; journal ok|FAILED`, then the
JSON. Fail-open: exits 0 whichever half failed, as Step 4 always was; 2 only for
bad input. The notability gate, the signature match, contradiction detection,
the investigation goals and the texts stay with the model.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 120
REQUIRED = ("title", "category", "takeaway")


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def experience_dir():
    from _paths import agent_dir
    agent = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT")
    if not agent:
        raise OSError("no agent is bound (MIND_AGENT unset)")
    return Path(agent_dir(agent)) / "experience"


def project_root():
    from _paths import PROJECT_ROOT
    return Path(PROJECT_ROOT)


def _list(v):
    return [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])


def render(goal, d, today):
    signals = _list(d.get("signals"))
    goals = _list(d.get("goals_created"))
    return "\n".join([
        "---",
        "type: execution_reflection",
        "goal_id: %s" % goal,
        "category: %s" % d["category"],
        "signals: [%s]" % ", ".join(signals),
        "date: %s" % today,
        "---",
        "# Execution Reflection: %s" % d["title"],
        "",
        "## Signals",
        "\n".join("- %s" % s for s in signals) or "none",
        "",
        "## Pattern Signature",
        str(d.get("pattern") or "none"),
        "",
        "## Contradiction Detection",
        str(d.get("contradiction") or "none"),
        "",
        "## Goals Created",
        "\n".join("- %s" % g for g in goals) or "none",
        "",
        "## Key Takeaway",
        str(d["takeaway"]),
        "",
    ])


def experience_body(goal, d, content_path):
    signals = ", ".join(_list(d.get("signals"))) or "none"
    body = {"id": "exp-exec-%s" % goal, "type": "execution_reflection", "category": d["category"],
            "summary": "Exec reflection on %s: %s -> %s" % (goal, signals, d["takeaway"]),
            "goal_id": goal, "content_path": content_path}
    nodes = _list(d.get("tree_nodes_related"))
    if nodes:
        body["tree_nodes_related"] = nodes
    return body


def journal_args(goal, d, exp_id, none_text="none"):
    goals = _list(d.get("goals_created"))
    return ["--goal", goal, "--outcome-class", "deep", "--entry-kind", "reflection",
            "--summary", "Execution reflection: %s" % d["title"],
            "--line", "Signals: %s" % (", ".join(_list(d.get("signals"))) or "none"),
            "--line", "Pattern: %s" % (d.get("pattern") or "none"),
            "--line", "Contradiction: %s" % (d.get("contradiction") or "none"),
            "--line", "Goals created: %d%s" % (len(goals), " (%s)" % "; ".join(goals) if goals else ""),
            "--line", "Experience: %s" % (exp_id or none_text)]


def record(goal, d, run=_run, exp_dir=None, root=None, today=None, dry_run=False, no_experience=False):
    missing = [k for k in (("title",) if no_experience else REQUIRED) if not d.get(k)]
    if missing:
        return 2, {"error": "missing field(s): %s" % ", ".join(missing)}
    if no_experience:
        args = journal_args(goal, d, None, "none — no learning occurred")
        out = {"goal": goal, "experience_id": None, "experience": "none"}
        if dry_run:
            return 0, dict(out, dry_run=True, journal=args)
        rc, so, se = run("journal-append.sh", *args)
        ok = rc == 0 and "[journal-append] ok" in (so or "")
        out["journal"] = "ok" if ok else "FAILED"
        if not ok:
            out["journal_error"] = ((se or "") + (so or "")).strip()[-300:]
        return 0, out
    today = today or date.today().isoformat()
    exp_dir = Path(exp_dir) if exp_dir else experience_dir()
    root = Path(root) if root else project_root()
    exp_id = "exp-exec-%s" % goal
    path = exp_dir / ("%s.md" % exp_id)
    try:
        content_path = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        content_path = path.as_posix()
    out = {"goal": goal, "experience_id": exp_id, "content_path": content_path}
    if dry_run:
        out.update(dry_run=True, markdown=render(goal, d, today),
                   body=experience_body(goal, d, content_path), journal=journal_args(goal, d, exp_id))
        return 0, out
    if path.exists():
        out["experience"] = "kept"
    else:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render(goal, d, today), encoding="utf-8")   # FIRST: the add needs the file
            rc, so, se = run("experience-add.sh", stdin=json.dumps(experience_body(goal, d, content_path)))
            out["experience"] = "archived" if rc == 0 else "FAILED"
            if rc != 0:
                out["experience_error"] = (se or so).strip()[-300:]
        except OSError as exc:
            out.update(experience="FAILED", experience_error=str(exc))
    rec_id = exp_id if out["experience"] in ("archived", "kept") else None
    rc, so, se = run("journal-append.sh", *journal_args(goal, d, rec_id))
    ok = rc == 0 and "[journal-append] ok" in (so or "")
    out["journal"] = "ok" if ok else "FAILED"
    if not ok:
        out["journal_error"] = ((se or "") + (so or "")).strip()[-300:]
    return 0, out


def summary(out):
    if "error" in out:
        return "exec-reflection: %s (nothing written)" % out["error"]
    if out.get("dry_run"):
        return "exec-reflection: %s (dry run, nothing written)" % (out["experience_id"] or "no experience")
    return "exec-reflection: %s %s; journal %s" % (out["experience_id"], out["experience"], out["journal"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--no-experience", action="store_true", help="no learning: journal only")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        d = json.loads(sys.stdin.read() or "{}")
    except ValueError as exc:
        ap.error("stdin is not JSON: %s" % exc)
    if not isinstance(d, dict):
        ap.error("stdin must be a JSON object")
    rc, out = record(a.goal, d, dry_run=a.dry_run, no_experience=a.no_experience)
    print(summary(out))
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
