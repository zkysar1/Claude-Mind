#!/usr/bin/env python3
"""One writer for the hand-built experience records.

Four skill steps archived an experience record by hand: /respond Step 6.1f (a user
correction), /respond Sub-step 7.5c (an interaction that created an artifact),
/research-topic "Archive Research Results as Experience" and /encode-session Lane 1.5
(a chat session's work, `chat_session`). Each had the model build an id, write the .md
trace, compose the record JSON field by field and pipe it to experience-add.sh. Four
things went wrong there, and this script owns them:

  * THE ID. All four ended in a date (`{date}`, or `<YYYY-MM-DD>-<slug>` for
    encode-session), and experience-add.sh refuses a duplicate id, so a second record
    of one kind (and slug) on one day was refused. The id here is
    `exp-<prefix>-<slug>-<UTC yyyy-mm-dd-HHMMSS>` (the time-stamped form /stop 1.5b
    already uses), and a .md already on disk at that path bumps a `-2`, `-3` suffix.
  * `created`. The first three passed it; the writer stamps it itself and ignores stdin's
    (experience.py "created is SCRIPT-OWNED"). It is not sent.
  * THE ORDER. The writer refuses a content_path that is not on disk, so the .md is
    written first. Its front matter carries id, type, category, goal_id and date: the
    fields experience-reconcile.py builds a row from when the add is refused
    `no_claim` and only the file travels (conventions/experience.md, "Registering a
    Relayed Record").
  * THE READ-BACK. experience-add.sh's rc is not proof the row landed (precheck
    digest 3: it "can exit rc=0 while REFUSING"). The row is read back with
    `experience-read.sh --id`, and it counts only when its content_path is this .md,
    so a duplicate-id refusal cannot read back someone else's row as a landing.

It writes nothing itself to a store: the row goes through experience-add.sh.

Usage:
  experience-record.sh --type user_correction|user_interaction|research|chat_session
      --slug <words> --category <c> --summary "<one line>" --body-file <path|->
      [--goal <id>] [--nodes k1,k2] [--anchor key | key=text]... [--tag <t>]...
      [--agent <name>]

`--body-file -` reads the body from stdin (a quoted heredoc). The script writes the
front matter and a `# <summary>` heading above the body. A bare `--anchor key` takes
its verbatim text from the body section headed `## key`; `key=text` gives it inline.
Each `--tag` adds one entry to the row's `tags` list (encode-session sends
`chat-derived`); with no `--tag` the row carries no `tags` key, as before. Tags go
into the row only, not the front matter, so a record registered from its .md alone
(exit 4) has none, as the hand-built encode-session record had none there either.

Prints one JSON object (status, id, content_path, md_kept, detail) and exits:
  0  landed: the row read back with this .md as its content_path
  2  usage: nothing was written
  3  not landed. md_kept false: the read-back found no such row, so the .md written
     here was removed again. md_kept true: the read-back was unreadable, so whether
     the row landed is unknown and the .md stays (status "unverified")
  4  no_claim: this box does not hold the agent's runner claim. The .md stays and
     travels; the holder registers it. Do no more, and never retry the add.
     The refusal is structural: no retry or refresh can succeed from this box. The
     holder's iteration-push runs experience-reconcile.py --post-merge after every
     integrate and adds a row for each experience .md git added since its watermark
     (conventions/experience.md, "Registering a Relayed Record", g-115-11292), so a
     later add for the same id on the holder's box is refused 409 duplicate_id, and a
     relay goal sits pending after its row exists (rb-101613: g-115-15158, filed
     2026-11-17; g-378-19052, filed 2026-12-17 and still pending on 2026-12-21 while
     its row read reconciled_by experience-reconcile.py). A holder that starts later
     seeds its watermark at its own HEAD and never examines the file: a manual
     experience-reconcile.py --apply sweep registers it then.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

# The record kinds that were built by hand, and the id prefix each already used
# (kept, so existing ids and the new ones share a prefix; `exp-encode-session-*` stays
# goal-less to experience.derive_goal_id_from_id). Every key is a member of
# experience.VALID_TYPES (the test checks).
PREFIX = {
    "user_correction": "user-correction",
    "user_interaction": "interaction",
    "research": "research",
    "chat_session": "encode-session",
}

ID_RE = re.compile(r"^exp-[a-z0-9._-]+$")  # experience.ID_RE
SLUG_MAX = 60
TIMEOUT = 120


class Usage(Exception):
    pass


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:SLUG_MAX].rstrip("-")


def body_section(body: str, key: str) -> str:
    """The text under the body heading `## <key>`, up to the next `#`/`##` heading."""
    lines, grab, found = [], False, False
    for line in body.splitlines():
        line = line.strip() if line.lstrip().startswith(("# ", "## ")) else line
        if line.startswith(("# ", "## ")):
            grab = line[3:].strip() == key if line.startswith("## ") else False
            found = found or grab
            continue
        if grab:
            lines.append(line)
    return "\n".join(lines).strip() if found else ""


def parse_anchor(raw: str, body: str) -> dict:
    """`key=text` is literal; a bare `key` takes the body section headed `## key`,
    so a verbatim quote is written once, inside a quoted heredoc, never as a shell arg."""
    key, sep, content = raw.partition("=")
    key = key.strip()
    if not sep:
        content = body_section(body, key)
        if not key or not content:
            raise Usage(f"--anchor {raw!r}: the body has no non-empty '## {raw}' section")
    if not key or not content.strip():
        raise Usage(f"--anchor must be key=text or a body section key, both non-empty: {raw!r}")
    return {"key": key, "content": content.strip()}


def build_id(prefix: str, slug: str, now: datetime) -> str:
    return f"exp-{prefix}-{slug}-{now.strftime('%Y-%m-%d-%H%M%S')}"


def render_md(rec: dict, body: str, date: str) -> str:
    lines = ["---", f"id: {rec['id']}", f"type: {rec['type']}",
             f"category: {rec['category']}"]
    if rec.get("goal_id"):
        lines.append(f"goal_id: {rec['goal_id']}")
    lines += [f"date: {date}", "---", f"# {rec['summary']}", "", body.strip("\n"), ""]
    return "\n".join(lines)


def default_run(script: str, args, stdin: str | None = None):
    from _runtime_bash import bash_cmd  # guard-580: never the System32 WSL stub
    try:
        p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                           capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", f"{script} could not run: {e}"
    return p.returncode, p.stdout, p.stderr


def read_back(run, rec_id: str, content_path: str):
    """'landed' | 'absent' | 'unreadable', with a detail string."""
    rc, out, err = run("experience-read.sh", ["--id", rec_id])
    if rc != 0:
        if "not_found" in err or "not_found" in out:
            return "absent", f"experience-read.sh --id {rec_id}: not found"
        return "unreadable", f"experience-read.sh --id rc={rc}: {(err or out).strip()[:300]}"
    try:
        row = json.loads(out)
    except ValueError:
        return "unreadable", "experience-read.sh --id printed no JSON"
    if isinstance(row, list):
        row = row[0] if len(row) == 1 else None
    if not isinstance(row, dict) or row.get("id") != rec_id:
        return "unreadable", "experience-read.sh --id returned another shape or id"
    if row.get("content_path") != content_path:
        return "absent", (f"row {rec_id} exists with content_path "
                          f"{row.get('content_path')!r}, not this .md")
    return "landed", "read back"


def record(opts, body: str, agent_dir: Path, project_root: Path, run, now: datetime):
    """Write the .md, add the row, read it back. Returns (exit_code, result dict)."""
    exp_dir = agent_dir / "experience"
    base = build_id(PREFIX[opts.type], opts.slug, now)
    rec_id, n = base, 1
    while (exp_dir / f"{rec_id}.md").exists():
        n += 1
        rec_id = f"{base}-{n}"
    if not ID_RE.match(rec_id):
        raise Usage(f"id {rec_id!r} does not match {ID_RE.pattern}")
    md_path = exp_dir / f"{rec_id}.md"
    try:
        content_path = md_path.relative_to(project_root).as_posix()
    except ValueError:
        content_path = md_path.as_posix()

    rec = {"id": rec_id, "type": opts.type, "category": opts.category,
           "summary": opts.summary, "content_path": content_path,
           "tree_nodes_related": opts.nodes, "verbatim_anchors": opts.anchors}
    if opts.goal:
        rec["goal_id"] = opts.goal
    if opts.tags:
        rec["tags"] = opts.tags

    out = {"id": rec_id, "content_path": content_path}
    try:
        exp_dir.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_md(rec, body, now.strftime("%Y-%m-%d")), encoding="utf-8")
    except OSError as e:
        out.update(status="not_landed", md_kept=False, detail=f"could not write the .md: {e}")
        return 3, out
    rc, a_out, a_err = run("experience-add.sh", [], json.dumps(rec, ensure_ascii=False))
    if rc != 0 and "no_claim" in a_err:  # the refusal body; a landed row may quote the words
        out.update(status="no_claim", md_kept=True,
                   detail="experience-add.sh refused no_claim; the .md travels and the "
                          "claim holder registers it. Do not retry the add.")
        return 4, out

    verdict, detail = read_back(run, rec_id, content_path)
    add_note = "" if rc == 0 else f"experience-add.sh rc={rc}: {(a_err or a_out).strip()[:300]}; "
    if verdict == "landed":
        out.update(status="landed", md_kept=True, detail=add_note + detail)
        return 0, out
    if verdict == "absent":
        md_path.unlink()
        out.update(status="not_landed", md_kept=False, detail=add_note + detail)
        return 3, out
    out.update(status="unverified", md_kept=True, detail=add_note + detail)
    return 3, out


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="experience-record.sh",
                                 description=__doc__.split("\n\n")[0])
    ap.add_argument("--type", required=True, choices=sorted(PREFIX))
    ap.add_argument("--slug", required=True)
    ap.add_argument("--category", required=True)
    ap.add_argument("--summary", required=True)
    ap.add_argument("--body-file", required=True)
    ap.add_argument("--goal")
    ap.add_argument("--nodes", default="")
    ap.add_argument("--anchor", action="append", default=[])
    ap.add_argument("--tag", action="append", default=[])
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""))
    return ap.parse_args(argv)


def stdin_idle(stdin, wait=2.0) -> bool:
    """True when a real POSIX stdin has nothing to read within `wait` seconds: an
    open-but-idle descriptor never sends EOF, so an unbounded read would wedge."""
    try:
        fd = stdin.fileno()
    except (AttributeError, ValueError, OSError):
        return False  # an in-memory stream (tests) or no descriptor
    if os.name == "nt":
        return False  # select() takes no pipes there
    import select
    ready, _, _ = select.select([fd], [], [], wait)
    return not ready


def validate(opts, stdin) -> str:
    """Normalize opts in place and return the body; Usage on any bad input."""
    opts.slug = slugify(opts.slug)
    if not opts.slug:
        raise Usage("--slug has no letters or digits")
    opts.category = opts.category.strip()
    opts.summary = " ".join(opts.summary.split())
    if not opts.category or not opts.summary:
        raise Usage("--category and --summary must be non-empty")
    opts.goal = (opts.goal or "").strip() or None
    opts.nodes = [k.strip() for k in opts.nodes.split(",") if k.strip()]
    opts.tags = []
    for tag in opts.tag:
        tag = tag.strip()
        if not tag:
            raise Usage("--tag must be non-empty")
        if tag not in opts.tags:
            opts.tags.append(tag)
    if opts.body_file == "-":
        if stdin_idle(stdin):
            raise Usage("--body-file - but nothing arrived on stdin in 2 s (pass the body "
                        "in a quoted heredoc); an idle stdin is refused, not waited on (g-115-4765)")
        body = stdin.read()
    else:
        try:
            body = Path(opts.body_file).read_text(encoding="utf-8")
        except OSError as e:
            raise Usage(f"--body-file unreadable: {e}")
    body = textwrap.dedent(body)  # a heredoc copied from indented skill prose
    if not body.strip():
        raise Usage("the body is empty")
    opts.anchors = [parse_anchor(a, body) for a in opts.anchor]
    return body


def main(argv=None, run=default_run, stdin=None, now=None, agent_dir=None,
         project_root=None) -> int:
    opts = parse_args(argv)
    try:
        body = validate(opts, stdin if stdin is not None else sys.stdin)
        if agent_dir is None:
            if not opts.agent:
                raise Usage("no agent: pass --agent or set MIND_AGENT")
            import _paths
            os.environ["MIND_AGENT"] = opts.agent  # the add and the read name this agent
            project_root = _paths.PROJECT_ROOT
            override = os.environ.get("MIND_AGENT_DIR")
            agent_dir = Path(override) if override else _paths.agent_dir(opts.agent)
            if not agent_dir.is_dir():
                raise Usage(f"agent dir {agent_dir} does not exist")
        code, out = record(opts, body, Path(agent_dir), Path(project_root), run,
                           now or datetime.now(timezone.utc))
    except Usage as e:
        print(f"[experience-record] {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
