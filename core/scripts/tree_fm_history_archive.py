#!/usr/bin/env python3
"""tree_fm_history_archive.py -- move a knowledge-tree node's provenance HISTORY
out of its front matter into an append-only archive file, behind one pointer key.

WHY. A node's `last_update_trigger` holds its current provenance (type, source,
session) and, over time, a history of earlier ones: prior_source_N,
prior_type_N, prior_session_N, prior_note_N, whole old triggers parked at the
top level as prior_update_trigger_N, and more. Two writers add history and
nothing removes it: authors who replace a source by hand, and the cross-box
merge, which demotes the losing side's source to prior_source_<max+1>
(coordination_merge._demote_prior_source). So the front matter grows with every
write. The merge cannot cap that growth without deleting provenance: it is a
pure, commutative function with no I/O, so it has nowhere to put what a cap
would drop. This tool is the writer-side half. It runs where I/O is allowed and
moves the history, verbatim, into a file built to hold it.

WHAT MOVES. Keys named prior_* or detail_prior*, plus superseded_source* and
superseded_trigger*, inside `last_update_trigger` and at the top level of the
front matter. Never superseded_by (a pointer to a successor node), never type,
source or session, never any other key.

WHAT IS WRITTEN (dry run unless --apply):
  1. world/knowledge/archive/<key>-trigger-history.md, created on first use and
     appended to after that: one dated section per move, holding the moved lines
     verbatim in a YAML block that loads back to exactly the moved keys, plus the
     node's pre-edit size and md5 and the last_updated line it replaced.
  2. the node, with the moved lines gone, one pointer key
     (last_update_trigger.prior_triggers_archived) naming the archive file, and
     front-matter last_updated set to today, so this copy beats any stale copy
     dated earlier when two boxes merge. A stale copy dated TODAY can still win
     the merge's tie and bring the history back, so a node already dated today
     is refused unless --allow-same-day.
  3. the index's last_updated for the node (tree-update.sh), when the node path
     came from the index (--key without --node-path).

Every check runs on the exact bytes to be written, before any write: the old
front matter loads with no duplicate keys; the new one loads with no duplicate
keys and equals the old one minus the moved keys plus the pointer and the new
date; the body is byte-identical; every removed or replaced line is in the
archive section; the archive section's YAML loads to the moved keys. On an
own-cloud store each write is a fenced put (the etag of the bytes just read)
followed by an independent read-back from the store; a mismatch stops the run.

USAGE (through the wrapper, which exports WORLD_PATH):
  tree-fm-history-archive.sh --scan [--min-bytes 2048] [--top 40] [--json]
  tree-fm-history-archive.sh --key <node-key> [--key ...] [--apply] [--allow-same-day]
  tree-fm-history-archive.sh --key <node-key> --node-path <file> [--apply]

EXIT CODES: 0 done (or dry run, or nothing to move), 1 a node was refused or a
write failed, 2 usage error.
"""
from __future__ import annotations

import argparse
import copy
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

TRIGGER = "last_update_trigger"
POINTER = "prior_triggers_archived"
HISTORY = re.compile(r"^(prior_|detail_prior|superseded_(source|trigger))")
KEY_LINE = re.compile(r"^( *)([A-Za-z0-9_][A-Za-z0-9_.-]*):(?:\s|$)")
DATE_LINE = re.compile(r"""^last_updated:(\s*)(['"]?)(\d{4}-\d{2}-\d{2})(['"]?)\s*$""")
TOOL = "core/scripts/tree_fm_history_archive.py"


class Refuse(Exception):
    """The node cannot be changed safely by this tool; the message says why."""


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses a mapping with a repeated key (guard-2388)."""


def _strict_mapping(loader, node):
    loader.flatten_mapping(node)
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise Refuse("duplicate key %r in the front matter" % (key,))
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _strict_mapping)


def strict_load(text):
    try:
        return yaml.load(text, Loader=_StrictLoader)  # noqa: S506 -- a SafeLoader subclass
    except Refuse:
        raise
    except (yaml.YAMLError, ValueError) as e:  # ValueError: impossible dates (rb-12837)
        raise Refuse("front matter does not parse: %s" % str(e).splitlines()[0])


def _spans(lines, start, end, indent):
    """Split lines[start:end] into spans keyed at exactly `indent`.

    A deeper line, a blank line, a comment or a sequence item at `indent`
    belongs to the span above it. Trailing blank lines are peeled off each span
    into a key-less span, so they stay where they are. Returns [key, s, e] lists.
    """
    raw = []
    for i in range(start, end):
        m = KEY_LINE.match(lines[i])
        if m and len(m.group(1)) == indent:
            raw.append([m.group(2), i, i + 1])
        elif raw:
            raw[-1][2] = i + 1
        else:
            raw.append([None, i, i + 1])
    out = []
    for key, s, e in raw:
        e2 = e
        while e2 > s + 1 and lines[e2 - 1].strip() == "":
            e2 -= 1
        out.append([key, s, e2])
        if e2 < e:
            out.append([None, e2, e])
    return out


def archive_rel(key):
    return "knowledge/archive/%s-trigger-history.md" % key


def pointer_value(key, today):
    return ("%s: earlier provenance keys of this node, moved there verbatim by %s; "
            "the file is append-only, newest move last (last move %s)" % (archive_rel(key), TOOL, today))


def archive_header(key):
    return (
        "# Provenance history: %s\n\n"
        "This file is append-only. Each section below is one move of earlier provenance keys\n"
        "(prior_source_N and its kin) out of the front matter of the tree node `%s`, made by\n"
        "%s to keep that front matter small. Newest section last. The node's\n"
        "`last_update_trigger.%s` key points here.\n\n"
        "To restore a section: put its YAML lines back into the node's front matter (the lines\n"
        "under `last_update_trigger:` go back under that key), drop the pointer key, and set\n"
        "`last_updated` to the value the section names. Edit the node with the Edit tool rather\n"
        "than copying a file over it, and expect the merge to keep whichever copy has the newer\n"
        "last_updated.\n" % (key, key, TOOL, POINTER))


def plan(text, key, node_rel, today, agent="unknown", sid="unknown", allow_same_day=False):
    """Compute the move for one node. Returns None when there is no history to
    move, else a dict with new_text, section, moved keys and byte counts.
    Raises Refuse when the node cannot be changed safely.

    A node with consistent CRLF line endings is planned on its LF form and
    written back with CRLF, so its body stays byte-identical; mixed or bare-CR
    line endings are refused."""
    src, eol = text, "\n"
    if "\r" in text:
        if text.count("\r") != text.count("\r\n") or text.count("\n") != text.count("\r\n"):
            raise Refuse("mixed or bare-CR line endings")
        eol, text = "\r\n", text.replace("\r\n", "\n")
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        raise Refuse("no front matter")
    try:
        close = lines.index("---", 1)
    except ValueError:
        raise Refuse("front matter is not closed")
    fm = lines[1:close]
    tail = lines[close:]
    old_obj = strict_load("\n".join(fm))
    if not isinstance(old_obj, dict):
        raise Refuse("front matter is not a mapping")
    trig = old_obj.get(TRIGGER)
    hist_top = [k for k in old_obj if HISTORY.match(str(k))]
    hist_child = [k for k in trig if HISTORY.match(str(k))] if isinstance(trig, dict) else []
    # The pointer this tool writes is itself prior_-named. Alone it is not
    # history to move (moving it would churn on every run); beside other
    # history it moves with them, so its old value is kept in the section.
    if not hist_top and not [k for k in hist_child if k != POINTER]:
        return None

    top = _spans(fm, 0, len(fm), 0)
    t_span = [sp for sp in top if sp[0] == TRIGGER]
    if len(t_span) != 1 or fm[t_span[0][1]].rstrip() != TRIGGER + ":" or not isinstance(trig, dict):
        raise Refuse("last_update_trigger is not a block mapping (flow or scalar style): convert it by hand first")
    _, ts, te = t_span[0]
    kids_start = ts + 1
    kids = [i for i in range(kids_start, te) if fm[i].strip()]
    indent = (len(fm[kids[0]]) - len(fm[kids[0]].lstrip(" "))) if kids else 2
    children = _spans(fm, kids_start, te, indent)

    moved_top = [sp for sp in top if sp[0] is not None and HISTORY.match(sp[0])]
    moved_child = [sp for sp in children if sp[0] is not None and HISTORY.match(sp[0])]
    if sorted(sp[0] for sp in moved_top) != sorted(str(k) for k in hist_top):
        raise Refuse("top-level history keys found by the parser and by the line scan differ")
    if sorted(sp[0] for sp in moved_child) != sorted(str(k) for k in hist_child):
        raise Refuse("trigger history keys found by the parser and by the line scan differ")

    lu = [i for i, l in enumerate(fm) if l.startswith("last_updated:")]
    if len(lu) != 1 or not DATE_LINE.match(fm[lu[0]]):
        raise Refuse("no single scalar last_updated date line")
    m = DATE_LINE.match(fm[lu[0]])
    if m.group(2) != m.group(4):
        raise Refuse("unbalanced quotes on last_updated")
    old_date = m.group(3)
    if old_date > today:
        raise Refuse("last_updated %s is after today %s" % (old_date, today))
    if old_date == today and not allow_same_day:
        raise Refuse("node already dated today: a stale same-day copy could win the merge tie and "
                     "bring the history back; run on a later day or pass --allow-same-day")
    old_lu_line = fm[lu[0]]
    new_lu_line = "last_updated:%s%s%s%s" % (m.group(1), m.group(2), today, m.group(4))

    ptr = pointer_value(key, today)
    ptr_line = "%s%s: %s" % (" " * indent, POINTER, json.dumps(ptr, ensure_ascii=False))
    drop = set()
    for _, s, e in moved_top + moved_child:
        drop.update(range(s, e))
    first_child = moved_child[0][1] if moved_child else None
    new_fm = []
    for i, line in enumerate(fm):
        if i == first_child:
            new_fm.append(ptr_line)
        if i == te and first_child is None:
            new_fm.append(ptr_line)
        if i in drop:
            continue
        new_fm.append(new_lu_line if i == lu[0] else line)
    if first_child is None and te == len(fm):
        new_fm.append(ptr_line)

    # The checks, on the exact bytes to be written.
    new_obj = strict_load("\n".join(new_fm))
    exp = copy.deepcopy(old_obj)
    for k in hist_top:
        del exp[k]
    for k in hist_child:
        del exp[TRIGGER][k]
    exp[TRIGGER][POINTER] = ptr
    exp["last_updated"] = strict_load(new_lu_line)["last_updated"]
    if new_obj != exp:
        raise Refuse("the new front matter does not load to the old one minus the moved keys")

    moved_lines = [fm[i] for _, s, e in moved_top for i in range(s, e)]
    child_lines = [fm[i] for _, s, e in moved_child for i in range(s, e)]
    block_lines = moved_lines + ([TRIGGER + ":"] + child_lines if child_lines else [])
    want = {k: old_obj[k] for k in hist_top}
    if hist_child:
        want[TRIGGER] = {k: trig[k] for k in hist_child}
    if strict_load("\n".join(block_lines)) != want:
        raise Refuse("the archive block does not load to the moved keys")

    removed, added = [], []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, fm, new_fm, autojunk=False).get_opcodes():
        if op in ("delete", "replace"):
            removed += fm[a1:a2]
        if op in ("insert", "replace"):
            added += new_fm[b1:b2]
    keep = set(moved_lines) | set(child_lines) | {old_lu_line}
    if any(l not in keep for l in removed) or any(l not in (ptr_line, new_lu_line) for l in added):
        raise Refuse("a removed or added line is outside the move")

    if eol.join(["---"] + fm + tail) != src:
        raise Refuse("internal: the split does not rebuild the input")
    new_text = eol.join(["---"] + new_fm + tail)
    pre = src.encode("utf-8")
    fence = "```"
    while fence in "\n".join(block_lines):
        fence += "`"
    n = len(hist_top) + len(hist_child)
    receipt = "- node before the move: %d B, md5 %s" % (len(pre), hashlib.md5(pre).hexdigest())
    section = (
        "\n## %s: %d key%s moved from %s\n\n"
        "%s\n"
        "- moved by %s, session %s, with %s\n"
        "- last_updated in the node was `%s`, now `%s`\n"
        "- the node kept every other key; its pointer here is last_update_trigger.%s\n%s\n"
        "%syaml\n%s\n%s\n" % (
            today, n, "" if n == 1 else "s", node_rel, receipt,
            agent, sid, TOOL, old_lu_line, new_lu_line, POINTER,
            "- the node's lines end in CRLF; the block below is LF\n" if eol == "\r\n" else "",
            fence, "\n".join(block_lines), fence))
    return {
        "new_text": new_text, "section": section, "receipt_line": receipt,
        "moved": [str(k) for k in hist_top] + ["%s.%s" % (TRIGGER, k) for k in hist_child],
        "history_bytes": len(eol.join(moved_lines + child_lines).encode("utf-8")),
        "fm_bytes_before": len(eol.join(fm).encode("utf-8")),
        "fm_bytes_after": len(eol.join(new_fm).encode("utf-8")),
        "bytes_before": len(pre), "bytes_after": len(new_text.encode("utf-8")),
    }


# ---------------------------------------------------------------- I/O layer

def _lp(p):
    p = os.path.abspath(p)
    if os.name == "nt" and not p.startswith("\\\\?\\"):
        return "\\\\?\\" + p
    return p


def _md5(b):
    return hashlib.md5(b).hexdigest()


class Store:
    """Local files, or the own-cloud store behind them (fenced put + read-back)."""

    def __init__(self):
        self.be = None
        if os.environ.get("STORAGE_BACKEND", "").strip().lower() == "local":
            return
        import storage_backend
        be = storage_backend.get_backend()
        if hasattr(be, "mirror_put") and hasattr(be, "_get_remote_raw"):
            self.be = be

    def read(self, path):
        """Return (local bytes or None, store bytes or None, etag or None)."""
        local = open(_lp(path), "rb").read() if os.path.exists(_lp(path)) else None
        if self.be is None:
            return local, local, None
        store, etag = self.be._get_remote_raw(self.be._s3_key(os.path.abspath(path)))
        if not etag:
            return local, None, None
        if _md5(store) != etag.strip('"'):
            raise Refuse("store object for %s is not a single-part object: cannot verify" % path)
        return local, store, etag

    def write(self, path, payload, etag, prior_local):
        os.makedirs(os.path.dirname(_lp(path)), exist_ok=True)
        tmp = path + ".fmh-tmp"
        with open(_lp(tmp), "wb") as f:
            f.write(payload)
        os.replace(_lp(tmp), _lp(path))
        if self.be is None:
            return
        try:
            self.be.mirror_put(os.path.abspath(path), payload, expected_version=etag, local_is_source=True)
        except Exception as e:  # ConflictError and transport errors alike
            if prior_local is None:
                os.remove(_lp(path))
            else:
                with open(_lp(path), "wb") as f:
                    f.write(prior_local)
            raise Refuse("fenced put refused for %s, store unchanged, local restored: %s" % (path, e))
        skey = self.be._s3_key(os.path.abspath(path))
        back = self.be._get_remote_raw(skey)[0]
        if _md5(back) != _md5(payload):
            time.sleep(8)
            back = self.be._get_remote_raw(skey)[0]
        if _md5(back) != _md5(payload):
            raise Refuse("read-back of %s does not match after one re-read: inspect the store before "
                         "anything else, do not re-run blindly (guard-5369)" % path)


def _world():
    w = os.environ.get("WORLD_PATH") or os.environ.get("MIND_WORLD")
    if not w:
        raise SystemExit("WORLD_PATH is not set: run through tree-fm-history-archive.sh")
    return w.replace("\\", "/").rstrip("/")


def _bash(args, stdin=None):
    from _runtime_bash import resolve_bash
    r = subprocess.run([resolve_bash()] + args, input=stdin, capture_output=True, text=True,
                       encoding="utf-8", timeout=600, cwd=str(HERE.parent.parent))
    return r.returncode, r.stdout, r.stderr


def run_one(key, node_path, args, store, world, today, agent, sid):
    from_index = node_path is None
    if from_index:
        rc, out, err = _bash(["core/scripts/tree-read.sh", "--node", key])
        if rc:
            raise Refuse("tree-read.sh --node %s rc=%d (not in the index?)" % (key, rc))
        node_path = world + "/" + json.loads(out)["file"][len("world/"):]
    rel = os.path.relpath(os.path.abspath(node_path), os.path.abspath(world)).replace("\\", "/")
    node_rel = "world/" + rel
    local, stored, etag = store.read(node_path)
    if local is None:
        raise Refuse("no local copy at %s" % node_path)
    if store.be is not None and (stored is None or stored != local):
        raise Refuse("local copy differs from the store (or is absent there): refresh first")
    p = plan(local.decode("utf-8"), key, node_rel, today, agent, sid, args.allow_same_day)
    if p is None:
        return {"key": key, "status": "nothing to move"}
    res = {"key": key, "node": node_rel, "moved": len(p["moved"]), "history_bytes": p["history_bytes"],
           "fm_bytes": [p["fm_bytes_before"], p["fm_bytes_after"]],
           "bytes": [p["bytes_before"], p["bytes_after"]], "archive": "world/" + archive_rel(key)}
    if not args.apply:
        res["status"] = "dry run"
        return res
    apath = world + "/" + archive_rel(key)
    a_local, a_store, a_etag = store.read(apath)
    if store.be is not None and a_local is not None and a_store != a_local:
        raise Refuse("archive local copy differs from the store: refresh first")
    base = a_local.decode("utf-8") if a_local is not None else archive_header(key)
    if p["receipt_line"] in base:
        res["archive_write"] = "section already recorded"
    else:
        store.write(apath, (base + p["section"]).encode("utf-8"), a_etag, a_local)
        res["archive_write"] = "appended" if a_local is not None else "created"
    store.write(node_path, p["new_text"].encode("utf-8"), etag, local)
    res["status"] = "moved"
    res["from_index"] = from_index
    return res


def scan(world, min_bytes, top, today):
    root = os.path.join(world, "knowledge", "tree")
    rows, refused = [], {}
    for dp, dns, fns in os.walk(_lp(root)):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in fns:
            if not fn.endswith(".md"):
                continue
            path = os.path.join(dp, fn)
            try:
                p = plan(open(path, "rb").read().decode("utf-8"), fn[:-3], fn, today, allow_same_day=True)
            except (Refuse, UnicodeDecodeError) as e:
                reason = str(e).split(":")[0]
                refused[reason] = refused.get(reason, 0) + 1
                continue
            if p and p["history_bytes"] >= min_bytes:
                rows.append({"key": fn[:-3], "history_bytes": p["history_bytes"],
                             "fm_bytes": p["fm_bytes_before"], "moved": len(p["moved"])})
    rows.sort(key=lambda r: -r["history_bytes"])
    return {"candidates": len(rows), "history_bytes_total": sum(r["history_bytes"] for r in rows),
            "refused": refused, "top": rows[:top]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--key", action="append", default=[], help="node key (repeatable)")
    ap.add_argument("--node-path", help="node file, instead of resolving --key through the index (one --key)")
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument("--allow-same-day", action="store_true", help="move even when the node is dated today")
    ap.add_argument("--scan", action="store_true", help="list nodes by history bytes, read-only")
    ap.add_argument("--min-bytes", type=int, default=2048, help="scan threshold on history bytes")
    ap.add_argument("--top", type=int, default=40, help="scan rows to print")
    ap.add_argument("--today", default=time.strftime("%Y-%m-%d", time.gmtime()))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    world = _world()
    if args.scan:
        out = scan(world, args.min_bytes, args.top, args.today)
        if args.json:
            print(json.dumps(out, indent=1))
        else:
            print("candidates (history >= %d B): %d, history total %d B; refused: %s" % (
                args.min_bytes, out["candidates"], out["history_bytes_total"], out["refused"]))
            for r in out["top"]:
                print("  %6d B history  %6d B fm  %3d keys  %s" % (
                    r["history_bytes"], r["fm_bytes"], r["moved"], r["key"]))
        return 0
    if not args.key or (args.node_path and len(args.key) != 1):
        ap.error("give --key (one key with --node-path), or --scan")
    agent = os.environ.get("MIND_AGENT", "unknown")
    sid = os.environ.get("MIND_SID", "unknown")
    store = Store()
    rc = 0
    stamp = []
    for key in args.key:
        try:
            res = run_one(key, args.node_path, args, store, world, args.today, agent, sid)
        except Refuse as e:
            res, rc = {"key": key, "status": "refused", "reason": str(e)}, 1
        if res.pop("from_index", False):
            stamp.append(key)
        print(json.dumps(res, ensure_ascii=False), flush=True)
    if stamp:
        # One index write for the whole run: every index write rewrites the whole file.
        src, out, err = _bash(["core/scripts/tree-update.sh", "--batch"], stdin=json.dumps({"operations": [
            {"op": "set", "key": k, "field": "last_updated", "value": args.today} for k in stamp]}))
        print(json.dumps({"index_stamp": len(stamp), "rc": src, "stderr": err.strip()[-300:]}))
        rc = rc or (1 if src else 0)
    return rc


if __name__ == "__main__":
    sys.exit(main())
