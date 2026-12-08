"""Node front-matter `last_updated` reader — SSOT for the tree write paths and
the drift audit (g-115-13274).

A node .md's front-matter `last_updated` is the single source of truth for its
freshness (g-001-67); the _tree.yaml per-node index value only MIRRORS it. A
newly registered node therefore has to take the date from the file, not from
the clock: add-child used to stamp today's date, which is right for a node
created today and wrong for a file written earlier and registered later (the
2026-10-22 orphan registration left 30 nodes whose index date was the
registration day, 14 of them reading index-AHEAD). Index-ahead cannot be
repaired backward afterwards: last_updated is a NEWER-wins merge field, so a
backward write does not survive the next peer merge (rb-7277, g-115-5509).

Imported by core/scripts/tree.py (cmd_add_child, cmd_batch),
mind_api/src/world/tree_write.py (_apply_add_child) and
core/scripts/tree-last-updated-drift-check.py, so the writer and its auditor
read the date with the same code. Same SSOT shape as _l1_pick.py: pure
functions, paths as args, no _paths import (daemon-import-safe per
.claude/rules/path-resolution.md).
"""
import re

import yaml

from _long_path import long_path  # guard-507: file I/O only, never a key

# Front matter is the leading `---\n ... \n---` block of a node .md file.
FM_RE = re.compile(r"\A---\s*\n(.*?)\n---", re.DOTALL)

_ISO_DATE_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")


def fm_last_updated_from_text(raw):
    """Return (YYYY-MM-DD str or None, error-or-None) from node .md text."""
    m = FM_RE.match(raw.replace("\r\n", "\n"))
    if not m:
        return None, "no_front_matter"
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except Exception:
        return None, "fm_parse_error"
    if not isinstance(fm, dict):
        return None, "fm_parse_error"
    lu = fm.get("last_updated")
    if lu is None:
        return None, "no_last_updated_field"
    return str(lu)[:10], None


def fm_last_updated(md_path):
    """Return (YYYY-MM-DD str or None, error-or-None) from a node .md file.

    Opened through long_path: on Windows a plain open fails once the absolute
    path passes MAX_PATH (260), and the drift audit read 121 deep nodes as
    read_error on the desktop box (fresh-eyes review, 2026-12-06).
    """
    try:
        raw = long_path(md_path).read_bytes().decode("utf-8")
    except Exception:
        return None, "read_error"
    return fm_last_updated_from_text(raw)


def registration_last_updated(today, md_path=None, body_text=None):
    """The index `last_updated` a node being registered should carry.

    The node's own front-matter date when it can be read, else `today` (the
    prior behaviour, kept for the register-then-author flow, where no file
    exists yet and the Layer A hook syncs the index when the body is written).
    `body_text` wins over `md_path`: an add-child `body` is what is about to
    replace the file. Fail-open by contract: a registration never fails
    because a date could not be read, and a value that is not an ISO date is
    never copied into the index.
    """
    try:
        if body_text:
            fm, err = fm_last_updated_from_text(body_text)
        elif md_path is not None:
            fm, err = fm_last_updated(md_path)
        else:
            return today
        if err is None and fm and _ISO_DATE_RE.match(fm):
            return fm
    except Exception:
        pass
    return today
