#!/usr/bin/env python3
"""tree-add-child-node — start a knowledge-tree CHILD node in one command.

THE GAP THIS CLOSES
-------------------
The tree-growth gate (tree-growth-gate.py) refuses a write that would grow a node
near its Read cap, and its remedy is a child node. Starting one by hand took
three steps: write the .md with front matter at a path derived from the parent,
register it with tree-update.sh, and add a bullet to the parent. A step skipped
leaves an unregistered body (guard-1296) or a registered node with no body
(rb-8572, guard-4836). This command is the whole procedure, so the refusal names
one command, and a writer who follows it cannot leave either half behind.

WHAT IT DOES, in order
----------------------
  1. Resolve the parent (--parent <key>, or --parent-file <path> as the gate's
     refusal prints it) and the child's file (tree-read.sh --child-path, the
     path rule /tree add uses).
  2. Register: one tree-update.sh --batch of add-child + propagate, the /tree add
     shape, so the dedup and child-limit gates run. New knowledge enters at
     EXPLORE 0.30, or CALIBRATE 0.55 with --verified
     (core/config/rationale/tree-node-initial-level.md).
  3. Read the registration back (guard-1314), then write the body: front matter,
     title, summary and the markdown read from stdin, LF, created exclusively
     (never over an existing file), fsynced.
  4. On own-cloud, push it through the PostToolUse hook route (rb-10818) and read
     the store back (guard-7080: an rc=0 push is not proof).
  5. Add `- **<key>** -- <summary>` to the parent's `## Children`, unless the
     tree-growth gate would refuse that growth or the parent's local copy differs
     from the store (guard-1050). The index lists the child either way.

WHY REGISTER FIRST
------------------
A refused registration (a sibling already covers the topic) then leaves nothing
behind. Writing the body first would leave a file to remove, and a file the sync
has already pushed cannot be removed: the store re-creates it. A registration
whose reply is lost can still land (guard-7374), so the read-back decides, never
the reply. If the command stops between the two steps, run it again unchanged: a
registered key whose file exists nowhere resumes at the body.

WHY THE COMMAND WRITES THE BODY, and not the daemon's add-child `body` field:
that path writes in text mode, so on Windows the node lands CRLF (3,435 of 3,454
tree nodes are LF, measured 2026-10-22), and it writes over an existing file.

Exit: 0 the child is registered and written (the store and pointer results are
in the JSON); 1 refused, nothing written; 2 usage; 3 registered but not written,
or the registration is unconfirmed (run the same command again).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _fileops import acquire_lock, release_lock  # noqa: E402
from _long_path import long_path  # noqa: E402  # guard-507: file I/O only, never a key
from _path_helpers import assert_not_cruft, normalize_msys_path  # noqa: E402
from _paths import PROJECT_ROOT, WORLD_DIR, resolve_file_path  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"
from _tree_growth_bound import check as growth_bound  # noqa: E402
import _store_land  # noqa: E402  # shared with world_move.py and world_delete.py
from _store_land import push, store_state  # noqa: E402  # attributes here, so tests stand them in

ENCODING_SOURCE = "tree-add-child-node"
LEVEL_NEW = ("EXPLORE", 0.30)
LEVEL_VERIFIED = ("CALIBRATE", 0.55)
KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
CHILDREN_RE = re.compile(r"^##\s+(?:children|child nodes)\b", re.IGNORECASE)
SECTION_END_RE = re.compile(r"^#{1,2}\s")
REGISTER_TIMEOUT = 150
READBACK_WAIT = 60      # seconds to wait for a registration whose reply was lost
# Windows MAX_PATH is 269; reserve 10 for the drive-letter prefix, the store
# root, and the world-relative path to the tree directory.  The remaining 259
# characters cover the key segments (with separators and the .md suffix).
# : 125 nodes exceeded 259 on Linux (longest 374); the cap prevents
# new nodes from worsening the problem.
MAX_KEY_LEN = 80


class Refused(Exception):
    """Stopped before any write. Exit 1."""


class Incomplete(Exception):
    """Registered, but the body is not written or the registration is unconfirmed. Exit 3."""


# ------------------------------------------------------------- pure helpers


def title_for(key):
    return " ".join(w.capitalize() for w in key.split("-"))


def node_text(title, summary, body, poignancy, source, sid, today):
    """The child's .md text (LF): front matter, then title and summary unless the
    body opens with its own H1, then the body."""
    fm = ["---",
          "topic: " + json.dumps(title, ensure_ascii=False),
          "last_updated: '" + today + "'",
          "poignancy: " + str(poignancy),
          "last_update_trigger:",
          "  type: tree_growth",
          "  source: " + json.dumps(source, ensure_ascii=False)]
    if sid:
        fm.append("  session: " + json.dumps(sid))
    fm.append("---")
    content = body.replace("\r\n", "\n").strip("\n")
    first = next((ln for ln in content.split("\n") if ln.strip()), "")
    if not first.startswith("# "):
        content = "# " + title + "\n\n" + summary + "\n\n" + content
    return "\n".join(fm) + "\n" + content + "\n"


def check_front_matter(text, title, poignancy, today):
    """Parse the front matter back and assert it BEFORE any write (guard-3150)."""
    import yaml
    parts = text.split("---\n", 2)
    meta = yaml.safe_load(parts[1]) if len(parts) == 3 else None
    trig = (meta or {}).get("last_update_trigger")
    if not (isinstance(meta, dict) and meta.get("topic") == title
            and meta.get("poignancy") == poignancy
            and str(meta.get("last_updated")) == today
            and isinstance(trig, dict) and trig.get("type") == "tree_growth"):
        raise Refused("the front matter built for the child did not parse back: " + repr(meta))


def add_pointer(text, key, summary):
    """`text` (LF) with a line naming child `key` in its `## Children` section, or
    None when the section already names it. Matches the section's own format: a
    table row after a table, else `- **key** -- summary`. With no section, one is
    appended at the end."""
    one_line = " ".join(summary.split())
    lines = text.split("\n")
    start = next((i for i, ln in enumerate(lines) if CHILDREN_RE.match(ln)), None)
    if start is None:
        return text.rstrip("\n") + "\n\n## Children\n\n- **" + key + "** -- " + one_line + "\n"
    end = next((j for j in range(start + 1, len(lines)) if SECTION_END_RE.match(lines[j])),
               len(lines))
    k = re.escape(key)
    named = re.compile(r"\*\*" + k + r"\*\*|`" + k + r"`|\|\s*" + k + r"\s*\|")
    if any(named.search(ln) for ln in lines[start + 1:end]):
        return None
    last = max((i for i in range(start + 1, end) if lines[i].strip()), default=None)
    if last is not None and lines[last].lstrip().startswith("|"):
        cells = lines[last].strip().strip("|").split("|")
        row = [key, one_line.replace("|", "\\|")] + [""] * max(0, len(cells) - 2)
        entry = "| " + " | ".join(row) + " |"
    else:
        entry = "- **" + key + "** -- " + one_line
    if last is None:
        at, insert = start + 1, ["", entry]
        if at < len(lines) and lines[at].strip():
            insert.append("")
    else:
        at, insert = last + 1, [entry]
    return "\n".join(lines[:at] + insert + lines[at:])


def virtual_path(p, world_dir):
    """`world/...` for a node file given in any form the gate or a shell prints."""
    s = normalize_msys_path(str(p)).replace("\\", "/")
    if s.startswith("//?/"):
        s = s[4:]
    if s.startswith("world/"):
        return s
    w = str(world_dir).replace("\\", "/").rstrip("/") + "/"
    same = s.lower().startswith(w.lower()) if os.name == "nt" else s.startswith(w)
    if same:
        return "world/" + s[len(w):]
    raise Refused("%s is not under the world directory %s" % (p, world_dir))


def telemetry_text(reason):
    """--encoding-reason travels as an argv word: drop what Windows corrupts (_runtime_bash)."""
    return " ".join(re.sub(r"[\"'{}\\]", " ", reason).split())[:200]


# ---------------------------------------------------------- wrapper calls


def _run(script, *args, stdin=None, timeout=120):
    r = subprocess.run(bash_cmd("core/scripts/" + script, *args), input=stdin,
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, cwd=str(PROJECT_ROOT))
    return r.returncode, r.stdout, r.stderr


def read_node(key):
    """The index entry for `key`, or None when the index has no such key."""
    rc, out, err = _run("tree-read.sh", "--node", key)
    if rc == 0:
        return json.loads(out)
    if "node_not_found" in err:
        return None
    raise RuntimeError("tree-read.sh --node %s failed (rc=%d): %s" % (key, rc, err.strip()[:400]))


def child_file(parent_key, key):
    rc, out, err = _run("tree-read.sh", "--child-path", parent_key, key)
    path = out.strip().replace("\\", "/")
    if rc != 0 or not path.startswith("world/") or not path.endswith("/" + key + ".md"):
        raise RuntimeError("tree-read.sh --child-path %s %s returned %r (rc=%d): %s"
                           % (parent_key, key, path, rc, err.strip()[:300]))
    return path


def key_for_file(vfile):
    rc, out, err = _run("tree-read.sh", "--summary", timeout=180)
    if rc != 0:
        raise RuntimeError("tree-read.sh --summary failed (rc=%d): %s" % (rc, err.strip()[:300]))
    nodes = (json.loads(out) or {}).get("nodes") or {}
    hits = [k for k, n in nodes.items()
            if isinstance(n, dict) and (n.get("file") or "").replace("\\", "/") == vfile]
    if len(hits) != 1:
        raise Refused("%s index entries name %s, so it is not one registered node; pass --parent <key>"
                      % (len(hits) or "no", vfile))
    return hits[0]


def register(parent_key, child, reason, no_dedup):
    """add-child + propagate in one batch. Returns (rc, the wrapper's message)."""
    op = {"op": "add-child", "key": parent_key, "child": child}
    if no_dedup:
        op["no_dedup"] = True
    args = ["--batch", "--encoding-source", ENCODING_SOURCE]
    if telemetry_text(reason):
        args += ["--encoding-reason", telemetry_text(reason)]
    payload = json.dumps({"operations": [op, {"op": "propagate", "key": parent_key}]})
    rc, out, err = _run("tree-update.sh", *args, stdin=payload, timeout=REGISTER_TIMEOUT)
    return rc, (err.strip() or out.strip())


# ------------------------------------------------------------------ store


def land(path, data):
    """Push `path`, then read the store back (_store_land.land). A one-line verdict, never
    an exception. This module's push and store_state are looked up at call time."""
    return _store_land.land(path, data, state=store_state, push_fn=push)


# ------------------------------------------------------------------ writes


def create_file(path, data):
    """Write a new file; never over an existing one (O_EXCL)."""
    assert_not_cruft(path.parent, "mkdir (tree-add-child-node)")
    lp = long_path(path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def replace_file(path, data):
    """Atomic rewrite. The temp name ends in .tmp, which the sync never pushes
    (owncloud_sync _EXCLUDE_GLOBS), and is removed if anything fails."""
    tmp = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    try:
        with open(long_path(tmp), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())    # guard-1179: on disk before the rename
        os.replace(long_path(tmp), long_path(path))
    finally:
        try:
            long_path(tmp).unlink()
        except FileNotFoundError:
            pass


def point_parent(parent_vfile, key, summary, dry_run=False):
    """Name the child in the parent's `## Children`. A verdict string; the child is
    registered whatever this returns."""
    keep = "; the index lists the child"
    pf = resolve_file_path(parent_vfile)
    lock = str(pf.with_name(pf.name + ".lock"))
    try:
        acquire_lock(lock, timeout=30, stale_seconds=60)
    except Exception as e:  # noqa: BLE001
        return "skipped: could not lock the parent (%s)%s" % (e, keep)
    try:
        try:
            raw = long_path(pf).read_bytes()
            state = store_state(pf, raw)
        except Exception as e:  # noqa: BLE001
            return "skipped: could not read the parent (%s)%s" % (e, keep)
        if state not in ("local", "match"):
            return ("skipped: the parent's local copy is not the store's (%s); a stale copy is "
                    "never edited (guard-1050)%s" % (state, keep))
        crlf = b"\r\n" in raw
        new = add_pointer(raw.decode("utf-8").replace("\r\n", "\n"), key, summary)
        if new is None:
            return "already listed in the parent's ## Children"
        try:
            refused = growth_bound(pf, new)
        except Exception as e:  # noqa: BLE001
            return "skipped: could not evaluate the growth bound (%s)%s" % (e, keep)
        if refused:
            return "skipped: the tree-growth gate would refuse it (%s)%s" % (refused[0], keep)
        if dry_run:
            return "would add"
        data = (new.replace("\n", "\r\n") if crlf else new).encode("utf-8")
        try:
            replace_file(pf, data)
            if long_path(pf).read_bytes() != data:
                return "FAILED: the parent read back different bytes after the write" + keep
        except Exception as e:  # noqa: BLE001 - the child is already written
            return "FAILED: could not rewrite the parent (%s)%s" % (e, keep)
    finally:
        release_lock(lock)
    return "added; " + land(pf, data)


# -------------------------------------------------------------------- run


def run(args, body):
    if not body.strip():
        raise Refused("stdin is empty: send the child's content (markdown) on stdin")
    if body.lstrip().startswith("---"):
        raise Refused("stdin starts with front matter: send only the content; the command writes the front matter")
    key = args.key
    if not KEY_RE.match(key):
        raise Refused("--key %r is not lowercase kebab-case" % key)
    if len(key) > MAX_KEY_LEN:
        raise Refused("--key is %d characters (max %d): %s... — shorten it so the "
                      "node's absolute path stays under the Windows 259-character "
                      "limit on deep trees (g-115-16956)" % (len(key), MAX_KEY_LEN, key[:40]))
    summary = " ".join(args.summary.split())
    if not summary:
        raise Refused("--summary is empty")
    title = args.title or title_for(key)
    level, confidence = LEVEL_VERIFIED if args.verified else LEVEL_NEW
    source = ENCODING_SOURCE + (": " + args.reason if args.reason else "")
    today = date.today().isoformat()
    text = node_text(title, summary, body, args.poignancy, source,
                     os.environ.get("MIND_SID", ""), today)
    check_front_matter(text, title, args.poignancy, today)
    data = text.encode("utf-8")

    try:
        parent_key = args.parent or key_for_file(virtual_path(args.parent_file, WORLD_DIR))
        if parent_key == key:
            raise Refused("the child key equals the parent key")
        parent = read_node(parent_key)
        if parent is None:
            raise Refused("no node %s in the index; tree-find-node.sh --text finds a key" % parent_key)
        vfile = child_file(parent_key, key)
        cfile = resolve_file_path(vfile)
        existing = read_node(key)
        if existing is not None:
            ef = (existing.get("file") or "").replace("\\", "/")
            resume = (ef == vfile and key in (parent.get("children") or [])
                      and not long_path(cfile).exists()
                      and store_state(cfile) in ("local", "absent"))
            if not resume:
                raise Refused("node %s already exists (%s): append there, or choose another key" % (key, ef))
        else:
            resume = False
            if long_path(cfile).exists() or store_state(cfile) not in ("local", "absent"):
                raise Refused("a file already exists at %s and no index entry names it; it is never "
                              "overwritten (the tree accounting census counts it)" % vfile)
    except Refused:
        raise
    except Exception as e:  # noqa: BLE001 - nothing is written yet
        raise Refused("could not check the parent, the child's key or its file: %s" % e)

    plan = {"key": key, "parent": parent_key, "file": vfile, "path": str(cfile),
            "bytes": len(data), "level": "%s %.2f" % (level, confidence)}
    if args.dry_run:
        plan.update(ok=True, dry_run=True, registration="resume" if resume else "new",
                    pointer=point_parent(parent["file"], key, summary, dry_run=True), text=text)
        return plan

    if not resume:
        child = {"key": key, "summary": summary, "poignancy": args.poignancy,
                 "capability_level": level, "confidence": confidence}
        try:
            rc, said = register(parent_key, child, args.reason, args.no_dedup)
        except subprocess.TimeoutExpired:
            rc, said = None, "no reply within %ds" % REGISTER_TIMEOUT
        if rc != 0:
            try:
                answered = "error" in json.loads(said)
            except (ValueError, TypeError):
                answered = False
            node = read_node(key)
            deadline = time.monotonic() + (0 if answered else READBACK_WAIT)
            while node is None and time.monotonic() < deadline:
                time.sleep(5)
                node = read_node(key)
            if node is None and answered:
                raise Refused("registration refused, nothing written: " + said[:600])
            if node is None:
                raise Incomplete("the registration did not confirm (%s) and %s is not in the index "
                                 "after %ds; nothing was written. Run the same command again: it "
                                 "resumes at the body if the registration landed late, and "
                                 "registers otherwise" % (said[:300], key, READBACK_WAIT))
    try:
        node = read_node(key)
    except Exception as e:  # noqa: BLE001
        raise Incomplete("could not read the registration back: %s; run the same command again" % e)
    if node is None or (node.get("file") or "").replace("\\", "/") != vfile:
        raise Incomplete("the index does not show %s at %s after registering; nothing was written; "
                         "check tree-read.sh --node %s" % (key, vfile, key))

    try:
        create_file(cfile, data)
        if long_path(cfile).read_bytes() != data:
            raise OSError("the body read back different bytes")
    except Exception as e:  # noqa: BLE001
        raise Incomplete("%s is registered but its body was not written (%s); run the same command "
                         "again: it resumes at the body" % (key, e))

    plan.update(ok=True, registration="resumed" if resume else "new", store=land(cfile, data))
    try:
        plan["pointer"] = point_parent(parent["file"], key, summary)
    except Exception as e:  # noqa: BLE001 - the child is registered and written
        plan["pointer"] = "FAILED: %s; the index lists the child" % e
    return plan


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    p = argparse.ArgumentParser(
        prog="tree-add-child-node.sh",
        description="Start a knowledge-tree child node: write it, register it under its parent, "
                    "and list it in the parent's ## Children. The content (markdown, no front "
                    "matter) comes on stdin; a title and the summary are added unless it opens "
                    "with its own '# ' heading.",
        epilog="Example: bash core/scripts/tree-add-child-node.sh --parent my-node --key my-topic "
               "--summary 'One line' --poignancy 5 <<'EOF' ... EOF")
    who = p.add_mutually_exclusive_group(required=True)
    who.add_argument("--parent", help="the parent node's key")
    who.add_argument("--parent-file", help="the parent node's file, as the tree-growth gate prints it")
    p.add_argument("--key", required=True, help="the new child's key, lowercase kebab-case")
    p.add_argument("--summary", required=True,
                   help="one line: the index summary and the parent's pointer")
    p.add_argument("--poignancy", required=True, type=int, choices=range(1, 11), metavar="1-10",
                   help="importance for later retrieval: 1-3 routine, 4-6 useful, 7-8 pivotal, "
                        "9-10 mission-altering")
    p.add_argument("--title", help="the heading and topic; default: the key in title case")
    p.add_argument("--verified", action="store_true",
                   help="verified this session against a primary source, a measurement or the "
                        "code: CALIBRATE 0.55 instead of EXPLORE 0.30")
    p.add_argument("--reason", default="", help="why the child exists (last_update_trigger.source)")
    p.add_argument("--no-dedup", action="store_true",
                   help="add even when the dedup gate names a sibling covering the topic")
    p.add_argument("--dry-run", action="store_true", help="print the plan and the text; write nothing")
    args = p.parse_args(argv)
    # A terminal on stdin would block the read: refuse instead of waiting.
    body = "" if sys.stdin.isatty() else sys.stdin.buffer.read().decode("utf-8")
    try:
        result = run(args, body)
    except Refused as e:
        print(json.dumps({"ok": False, "refused": str(e)}, ensure_ascii=False, indent=2))
        print("tree-add-child-node: refused, nothing written: %s" % e, file=sys.stderr)
        return 1
    except Incomplete as e:
        print(json.dumps({"ok": False, "incomplete": str(e)}, ensure_ascii=False, indent=2))
        print("tree-add-child-node: INCOMPLETE: %s" % e, file=sys.stderr)
        return 3
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
