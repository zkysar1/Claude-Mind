#!/usr/bin/env python3
"""PreToolUse[Write|Edit|MultiEdit] gate — a tree node near its Read cap grows by a topical CHILD.

THE GAP THIS CLOSES
-------------------
Every encoding writer (aspirations-state-update Step 8, encode-session Lane 1.1,
reflect-tree-update, /tree edit, the consolidate drain) picks a node and APPENDS
a dated section to it. None checks the node's size first. The OVER-CAP banner on
tree_write_fence.record (g-115-3861) speaks after the write has landed, and only
once the node is already past the cap, so nodes grow straight through it:
test_tree_write_fence_overcap.py records a node that re-grew 26.9 KB -> 80 KB
after its split, and on 2026-10-20 a production node crossed the cap with a new
dated section while its OWN decision rule told the next writer to use a sibling.
An instruction or an advisory does not bind the writer; a refusal does.

THE RULE
--------
The gate binds only when the node, as it would be AFTER the write, is at or over
NEAR_CAP_TOKENS: 0.8 of the Read cap, the detector's own proactive trigger
(tree.yaml pruning.distill_token_ratio). There it refuses a write that
  1. grows the node at all while the result is at or over the Read cap (the
     ceiling: past it the node comes back truncated on every Read, guard-4701);
  2. adds more than BAND_MAX_NET_BYTES bytes, whatever their shape; or
  3. adds a dated section: more append-section markers after than before, by
     the detector's own predicate (tree.py _analyze_node_body).
The refusal names the remedy: tree-add-child-node.sh, one command that writes a
topical child, registers it under the node and lists it in the node's
`## Children`.

WHY A BYTE ALLOWANCE BESIDE THE SECTION RULE: the section rule sees one shape. A
decision-rule bullet is not a dated section, and on hypothesis-calibration.md
such bullets ran about 1.9 KB each, so that node was set to re-cross the band
with the next one and reach the cap about six later (g-115-7367, 2026-10-21).
BAND_MAX_NET_BYTES still admits a correction in place, a short rule or a pointer
to a child. WHY A CEILING: below the cap these rules bound shapes and sizes; at
the cap, growth itself is the defect, so no shape is exempt.

Not refused: a write that leaves the node under the band (a split stub, a
distill); below the cap, a write that adds at most BAND_MAX_NET_BYTES and no
dated section; at or over the cap, a write that does not grow the node (a
correction that keeps or cuts its length); a write that creates the file,
however large (a new child is the remedy itself); anything outside
knowledge/tree. A write whose result cannot be computed (an old_string that is
not in the file, which the tool refuses anyway) is approved.

WHY A DENY, when tree_write_fence says "detect, not prevent": the fence's risk is
a false positive from a RACE, which wedges the loop. This condition is
deterministic (the same write is refused every time, for the reason it states)
and its remedy is always available (a write that creates a file is never
refused), so a refusal cannot wedge.

SAFETY: fail open on ANY error (guard-141, guard-591). Empty stdout + exit 0 =
approve with no mutation. The deny reason is built by concatenation and has a
fallback, so a bug while composing it still refuses (guard-3803).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from _path_helpers import normalize_msys_path
    from hook_helpers import (
        approve_no_mutation,
        emit_deny,
        extract_file_path,
        stdin_json_or_approve,
    )
    from tree_write_fence import CHARS_PER_TOKEN, READ_CAP_TOKENS, in_scope
except Exception:
    # Helpers unavailable — fail open.
    sys.exit(0)

# == tree.yaml pruning.distill_token_ratio (pinned by test_tree_growth_gate.py).
# CHARS_PER_TOKEN and READ_CAP_TOKENS come from tree_write_fence, whose own test
# pins them to tree.py and tree.yaml.
NEAR_CAP_RATIO = 0.8
NEAR_CAP_TOKENS = int(READ_CAP_TOKENS * NEAR_CAP_RATIO)
# Most bytes one write may add inside the band (rule 2 of the docstring).
BAND_MAX_NET_BYTES = 600

# PINNED COPY of tree.py's append-section predicate (_APPEND_SECTION_STAMP,
# _APPEND_BOLD_SECTION and the marker test in _analyze_node_body). Importing
# tree.py (yaml plus a multi-thousand-line module) onto a per-write hook was
# rejected for the reason tree_write_fence gives; test_tree_growth_gate.py runs
# both predicates over the same fixtures and fails on any disagreement.
_STAMP = re.compile(r"g-\d+-\d+|\d{4}-\d{2}-\d{2}")
_BOLD = re.compile(r"\*\*(.{1,4000}?)\*\*")

_FALLBACK_REASON = (
    "REFUSED: tree-growth gate. This write grows a knowledge-tree node at 80% "
    "or more of its Read cap by more than one write may add there. Put the new "
    "content in a child node: bash core/scripts/tree-add-child-node.sh --help"
)


def append_sections(text: str) -> int:
    """Count append-grown section markers in a node body, as tree.py does."""
    n = 0
    for line in text.splitlines(keepends=True):
        s = line.lstrip()
        marker = None
        if s.startswith("#"):
            marker = s
        else:
            bold = _BOLD.match(line)
            if bold:
                marker = bold.group(1)
        if marker is not None:
            low = marker.lower()
            if ("refresh" in low or "verified values" in low
                    or _STAMP.search(marker)):
                n += 1
    return n


def _lf(s):
    return s.replace("\r\n", "\n") if isinstance(s, str) else s


def _disk_size(text: str, crlf: bool) -> int:
    """Bytes of LF `text` on disk: a CRLF node spends one more byte per line."""
    return len(text.encode("utf-8")) + (text.count("\n") if crlf else 0)


def after_text(tool_name: str, tool_input: dict, before: str):
    """The node text (LF) as it would be after the write, or None if unknowable."""
    if tool_name == "Write":
        content = tool_input.get("content")
        return _lf(content) if isinstance(content, str) else None
    if tool_name == "Edit":
        edits = [tool_input]
    elif tool_name == "MultiEdit":
        edits = tool_input.get("edits")
        if not isinstance(edits, list):
            return None
    else:
        return None
    text = before
    for e in edits:
        if not isinstance(e, dict):
            return None
        old, new = _lf(e.get("old_string")), _lf(e.get("new_string"))
        if not isinstance(old, str) or not isinstance(new, str):
            return None
        if not old or old not in text:
            return None
        if e.get("replace_all"):
            text = text.replace(old, new)
        else:
            text = text.replace(old, new, 1)
    return text


def _resolve(file_path: str) -> Path:
    """The file on disk. A virtual world/ or meta/ path goes through _paths.

    On Windows an MSYS `/c/...` path is rewritten to `C:/...` first: Windows
    Python reads `/c/...` as `C:\\c\\...`, so an existing node read as empty.
    """
    p = Path(normalize_msys_path(file_path))
    if p.is_absolute() or p.exists():
        return p
    try:
        from _paths import resolve_file_path
        return Path(resolve_file_path(file_path))
    except Exception:
        return p


def decide(file_path: str, tool_name: str, tool_input: dict):
    """None to approve, else the measurements behind a refusal."""
    path = _resolve(file_path)
    read_path = path
    if os.name == "nt" and len(str(path)) >= 260:
        # Past legacy MAX_PATH a plain read raises FileNotFoundError on a file
        # that exists. _paths is imported only here, as resolve_file_path is.
        try:
            from _paths import _longpath_safe
            read_path = _longpath_safe(path)
        except Exception:
            pass
    try:
        raw = read_path.read_bytes()
    except FileNotFoundError:
        # The write creates the file: a new child is the remedy, never refused.
        return None
    before = raw.decode("utf-8").replace("\r\n", "\n")
    after = after_text(tool_name, tool_input, before)
    if after is None:
        return None
    crlf = b"\r\n" in raw
    size = _disk_size(after, crlf)
    tokens = int(size / CHARS_PER_TOKEN)
    if tokens < NEAR_CAP_TOKENS:
        return None
    before_size = _disk_size(before, crlf)
    net = size - before_size
    b, a = append_sections(before), append_sections(after)
    if net > 0 and tokens >= READ_CAP_TOKENS:
        rule = "ceiling"
    elif net > BAND_MAX_NET_BYTES:
        rule = "band"
    elif a > b:
        rule = "dated"
    else:
        return None
    return {"path": path, "tokens": tokens, "net": net, "rule": rule,
            "before": b, "after": a,
            "over_before": int(before_size / CHARS_PER_TOKEN) >= READ_CAP_TOKENS}


def deny_reason(v) -> str:
    """Concatenation only: the text quotes JSON (guard-3803)."""
    path = str(v["path"]).replace("\\", "/")
    pct = str(int(100 * v["tokens"] / READ_CAP_TOKENS))
    band = format(NEAR_CAP_TOKENS, ",") + " est_tokens (80% of the cap)"
    if v["rule"] == "ceiling":
        why = ("It grows the node by " + format(v["net"], ",") + " bytes, and at the "
               "cap a write may not grow a node at all: past the cap it comes back "
               "truncated on every Read.")
    elif v["rule"] == "band":
        why = ("It adds " + format(v["net"], ",") + " bytes; from " + band + " one "
               "write may add at most " + str(BAND_MAX_NET_BYTES) + ".")
    else:
        why = ("It adds a dated section (" + str(v["before"]) + " -> "
               + str(v["after"]) + "); from " + band + " dated sections go into "
               "child nodes.")
    tail = ""
    if v.get("over_before"):
        tail = (" This node is already over the cap: move its existing sections "
                "into children with /tree split-overcap.")
    return (
        "REFUSED: tree-growth gate.\n\n"
        "After this write `" + path + "` would be ~" + format(v["tokens"], ",")
        + " est_tokens, " + pct + "% of the ~" + format(READ_CAP_TOKENS, ",")
        + "-token Read cap. " + why + "\n\n"
        "Put the new content in a CHILD node with one command. It writes the "
        "child, registers it under this node and lists it in this node's "
        "`## Children`:\n\n"
        "bash core/scripts/tree-add-child-node.sh --parent-file '" + path + "' "
        "--key <child-key> --summary '<one line>' --poignancy <1-10> <<'EOF'\n"
        "<the new content: markdown, no front matter>\n"
        "EOF\n\n"
        "If a child already covers the topic, the command names it: append there "
        "instead.\n\n"
        "Not refused: a write that does not grow the node (a correction in place, "
        "a trim), and below the cap an addition of at most "
        + str(BAND_MAX_NET_BYTES) + " bytes with no dated section (a short rule, "
        "a pointer). Never delete existing knowledge to make room." + tail
    )


def main():
    try:
        data = stdin_json_or_approve()
        if not isinstance(data, dict):
            approve_no_mutation()

        tool_name = data.get("tool_name", "")
        if tool_name not in ("Write", "Edit", "MultiEdit"):
            approve_no_mutation()

        tool_input = data.get("tool_input", {})
        file_path = extract_file_path(tool_input)
        if not file_path or not in_scope(file_path):
            approve_no_mutation()

        verdict = decide(file_path, tool_name, tool_input)
        if verdict is None:
            approve_no_mutation()

        try:
            reason = deny_reason(verdict)
        except Exception:
            reason = _FALLBACK_REASON
        emit_deny(reason)
    except Exception:
        # Bottom catch-all — never block on a gate bug
        try:
            sys.exit(0)
        except Exception:
            pass


if __name__ == "__main__":
    main()
