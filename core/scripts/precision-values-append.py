#!/usr/bin/env python3
"""precision-values-append.py: format, append and audit a node's `## Verified Values`.

The four precision callers (consolidate Step 2 c/e, state-update Step 8 b/d,
reflect-tree-update Step 2, the encoding protocol digest's PRECISION steps) each had
the model render the precision manifest into the canonical line format by hand, find
or create the section, append with Edit, then re-read the node and check every item
(the PRECISION AUDIT). The model still extracts the manifest; this does the rest.

Stdin: the precision manifest (core/config/conventions/precision-encoding.md), a JSON
list of {type, label, value, unit, context}, or one such object. Empty stdin or []
exits 0 with reason=no_values_passed.

Line format (the convention's):  - **{label}**: `{value}` {unit} — {context}
(unit and context are dropped when empty; a value holding a backtick is fenced with
double backticks.)

Per item it prints `▸ VERIFIED VALUE: appended|present|skipped: <label>`; present means
a line with the same label and value is already in the section. The section is created
when missing. After the write the node is re-read and every item checked; the last line
is `verified_values_count=<N> appended=<M> present=<K> missing_after_write=<J>`.

Exit 1 when missing_after_write > 0, when the tree-growth bound refuses the append
(nothing written; the same bound decision-rules-append.py asks), or on bad input.

Front matter: a direct write is not a tool call, so the T21 hook never stamps it; the
session/last_updated stamps are refreshed with decision-rules-append.py's own
stamp_session and canonical stamper call (g-115-5831), never a second copy of them.
"""

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

from _tree_growth_bound import check as growth_bound  # noqa: E402
from tree import resolve_node_path  # noqa: E402

SECTION_HEADING = "## Verified Values"

#: The kind tags of claim-kinds.md — how a value is known. The writer only
#: ever prints a tag the convention already names, and never invents one.
KIND_TAGS = frozenset({"definition", "convention", "decision", "measured",
                       "derived", "generalisation", "reported"})

_spec = importlib.util.spec_from_file_location(
    "decision_rules_append", Path(__file__).parent / "decision-rules-append.py")
_dra = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_dra)


def value_key(item):
    """`- **{label}**: `{value}`` (the part that identifies an entry), or None."""
    label = str(item.get("label") or "").strip()
    value = str(item.get("value") if item.get("value") is not None else "").strip()
    if not label or not value:
        return None
    code = "`` %s ``" % value if "`" in value else "`%s`" % value
    return "- **%s**: %s" % (label, code)


def format_value(item):
    line = value_key(item)
    if line is None:
        return None
    unit = str(item.get("unit") or "").strip()
    if unit:
        line += " " + unit
    context = str(item.get("context") or "").strip()
    if context:
        line += " — " + context
    # How the value is KNOWN (claim-kinds.md): the optional `kind` names it and
    # the `source` locates it, so a value from a page of the past is written as
    # [reported] with its locator, never as [measured] (). A tag is
    # never invented: no kind, no tag.
    kind = str(item.get("kind") or "").strip()
    if kind:
        if kind not in KIND_TAGS:
            out_kind = " ".join(sorted(KIND_TAGS))
            raise ValueError("unknown kind %r: one of %s" % (kind, out_kind))
        src = str(item.get("source") or "").strip()
        tag = "[%s]" % kind if not src else "[%s] — %s" % (kind, src)
        line += " " + tag
    return line


def section_lines(body):
    out, inside = [], False
    for line in body.splitlines():
        s = line.strip()
        if s == SECTION_HEADING:
            inside = True
            continue
        if inside and s.startswith("## "):
            break
        if inside and s.startswith("- "):
            out.append(s)
    return out


def is_present(key, lines):
    """Same label AND same value already in the section (unit/context may differ)."""
    return any(x == key or x.startswith(key + " ") for x in lines)


def insert_values(body, new_lines):
    lines = body.splitlines()
    start = end = None
    for i, line in enumerate(lines):
        if line.strip() == SECTION_HEADING:
            start = i
            continue
        if start is not None and line.startswith("## ") and i > start:
            end = i
            break
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [SECTION_HEADING, ""] + list(new_lines) + [""]
    else:
        at = end if end is not None else len(lines)
        while at - 1 > start and not lines[at - 1].strip():
            at -= 1
        lines[at:at] = list(new_lines)
    return "\n".join(lines) + "\n"


def append(node_path, items, dry_run=False, sid=None, out=print):
    """Returns (exit_code, counts)."""
    raw = node_path.read_bytes()
    crlf = b"\r\n" in raw
    body = raw.decode("utf-8").replace("\r\n", "\n")
    existing = section_lines(body)
    appended, present, keys = [], [], []
    for item in items:
        try:
            line = format_value(item) if isinstance(item, dict) else None
        except ValueError as e:
            out("▸ VERIFIED VALUE: bad kind: %s" % e)
            return 1, {"count": len(existing), "appended": 0, "present": 0, "missing": 0}
        key = value_key(item) if line else None
        if line is None:
            out("▸ VERIFIED VALUE: skipped (missing label or value): %s" % json.dumps(item))
            continue
        if is_present(key, existing + appended):
            out("▸ VERIFIED VALUE: present: %s" % item.get("label"))
            present.append(key)
        else:
            appended.append(line)
            keys.append(key)
    counts = {"count": len(existing), "appended": 0, "present": len(present), "missing": 0}
    if appended:
        new_body = insert_values(body, appended)
        new_body = _dra.stamp_session(new_body, sid if sid is not None
                                      else os.environ.get("MIND_SID", "").strip())
        try:
            refused = growth_bound(node_path, new_body)
        except Exception as e:  # noqa: BLE001 — fail open, as the gate does (guard-141)
            refused = None
            out("WARN: tree-growth bound not evaluated (%s); appending unbounded" % e)
        if refused:
            for line in appended:
                out("▸ VERIFIED VALUE: refused (tree-growth %s): %s" % (refused[0], line))
            out(refused[1])
            out("These values go to the child of this node that covers their topic: re-run "
                "with --node-path set to its file.")
            out("verified_values_count=%d appended=0 present=%d missing_after_write=0 refused=%d"
                % (len(existing), len(present), len(appended)))
            return 1, counts
        if dry_run:
            for line in appended:
                out("▸ VERIFIED VALUE: would append: %s" % line)
            counts.update(count=len(existing) + len(appended), appended=len(appended))
            out("verified_values_count=%d appended=%d present=%d missing_after_write=0 dry_run=1"
                % (counts["count"], counts["appended"], counts["present"]))
            return 0, counts
        node_path.write_bytes((new_body.replace("\n", "\r\n") if crlf else new_body).encode("utf-8"))
        _dra._stamp_front_matter(node_path)
        for line in appended:
            out("▸ VERIFIED VALUE: appended: %s" % line)
    # PRECISION AUDIT: re-read what landed and check every item.
    after = section_lines(node_path.read_bytes().decode("utf-8").replace("\r\n", "\n"))
    missing = [k for k in keys + present if not is_present(k, after)]
    for line in missing:
        out("▸ VERIFIED VALUE: MISSING after write: %s" % line)
    counts.update(count=len(after), appended=len(appended), missing=len(missing))
    out("verified_values_count=%d appended=%d present=%d missing_after_write=%d"
        % (counts["count"], counts["appended"], counts["present"], counts["missing"]))
    return (1 if missing else 0), counts


def main(argv=None, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--node-path", required=True,
                    help="tree node .md (repo-relative, absolute, world/knowledge/tree/... or <cat>/<node>.md)")
    ap.add_argument("--dry-run", action="store_true", help="report, write nothing")
    a = ap.parse_args(argv)
    raw = (stdin if stdin is not None else ("" if sys.stdin.isatty() else sys.stdin.read())).strip()
    if not raw:
        print("verified_values_count=0 appended=0 present=0 missing_after_write=0 reason=no_values_passed")
        return 0
    try:
        payload = json.loads(raw)
    except ValueError as e:
        print("ERROR: invalid stdin JSON: %s" % e, file=sys.stderr)
        return 1
    items = [payload] if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        print("ERROR: stdin JSON must be an object or a list", file=sys.stderr)
        return 1
    if not items:
        print("verified_values_count=0 appended=0 present=0 missing_after_write=0 reason=no_values_passed")
        return 0
    node_path = resolve_node_path(a.node_path)
    if not node_path.exists():
        print("ERROR: node path does not exist: %s (from --node-path %r)" % (node_path, a.node_path),
              file=sys.stderr)
        return 1
    rc, _ = append(node_path, items, a.dry_run)
    return rc


if __name__ == "__main__":
    sys.exit(main())
