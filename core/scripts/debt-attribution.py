#!/usr/bin/env python3
"""Does this tree-node update pay this knowledge debt?

Read-only predicate for the knowledge-debt sweep (core/config/encoding-protocol-digest.md
Section E step 1). A node dated on or after a debt proves only that somebody
edited the node, not that the edit wrote what the debt asked for, so a keyed
debt resolves only when the update can be traced to it:

  * first: the debt has a date (`created`, else `_item_ts`) and a node_key, and
    the node's `last_updated` is on or after that date (date parts only);
  * reason "stale-high-retrieval": that date test is enough, because the debt
    asks only that the node be looked at;
  * any other reason also needs one of: `last_update_trigger.type` is
    "debt-reconciliation"; the trigger source names the debt's payer
    (`routed_goal`) or repeats the start of the debt's reason; or a `--term`
    the caller picked from the owed fact is in the node body.

The debt's `source_goal` is not accepted as evidence: it is the goal that filed
the debt, and it closes after filing it whether or not it paid (rb-100241).
A term that only names the node itself (part of its key or title) is ignored.

Usage:
  echo '<debt json>' | bash core/scripts/debt-attribution.sh \
      --node-file <path, "world/..." accepted> [--term T]...

Prints {"resolve": bool, "why": str, "debt_date": str|null,
"node_last_updated": str|null}. Exit 0: judged. Exit 2: could not judge, and the
caller must not resolve the debt.
"""
import argparse
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import resolve_file_path  # noqa: E402

DATE_ONLY_REASON = "stale-high-retrieval"
REASON_HEAD_CHARS = 40
REASON_HEAD_MIN = 12
TERM_MIN = 3

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}$")
_FRONT_MATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)


def _day(value):
    """The date part of a stamp, or None when it is not a date."""
    text = str(value or "")[:10]
    return text if _DATE_RE.match(text) else None


def _flat(text):
    return " ".join(str(text or "").lower().split())


def _alnum(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _names_goal(source, goal_id):
    return bool(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(goal_id), source))


def split_node(text):
    """(front matter mapping, body) of a tree node file."""
    text = text.replace("\r\n", "\n")
    match = _FRONT_MATTER_RE.match(text)
    if not match:
        return {}, text
    meta = yaml.safe_load(match.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError("node front matter is not a mapping")
    return meta, text[match.end():]


def usable_terms(terms, node_names):
    """Split caller terms into (usable, ignored)."""
    names = [_alnum(name) for name in node_names if name]
    usable, ignored = [], []
    for term in terms:
        key = _alnum(term)
        if len(key) < TERM_MIN or any(key in name for name in names):
            ignored.append(term)
        else:
            usable.append(term)
    return usable, ignored


def judge(debt, node_text, node_stem="", terms=()):
    """Verdict dict for one debt against one node's file text."""
    meta, body = split_node(node_text)
    debt_day = _day(debt.get("created")) or _day(debt.get("_item_ts"))
    node_day = _day(meta.get("last_updated"))

    def verdict(resolve, why):
        return {"resolve": resolve, "why": why, "debt_date": debt_day,
                "node_last_updated": node_day}

    if not debt.get("node_key"):
        return verdict(False, "null node_key: the null-key step judges this debt")
    if not debt_day:
        return verdict(False, "the debt has no date")
    if not node_day:
        return verdict(False, "the node has no last_updated date")
    if node_day < debt_day:
        return verdict(False, "the node was last updated before the debt")

    reason = str(debt.get("reason") or "").strip()
    if reason == DATE_ONLY_REASON:
        return verdict(True, "stale-high-retrieval: any update since the debt pays it")

    trigger = meta.get("last_update_trigger")
    if isinstance(trigger, dict):
        trigger_type = trigger.get("type")
        source = str(trigger.get("source") or "")
    else:
        trigger_type = None
        source = str(trigger or "")

    if trigger_type == "debt-reconciliation":
        return verdict(True, "the update is a debt-reconciliation")
    payer = str(debt.get("routed_goal") or "")
    if payer and _names_goal(source, payer):
        return verdict(True, "the update source names the debt's routed_goal %s" % payer)
    head = _flat(reason)[:REASON_HEAD_CHARS]
    if len(head) >= REASON_HEAD_MIN and head in _flat(source):
        return verdict(True, "the update source repeats the debt's reason")

    heading = re.search(r"^# (.+)$", body, re.M)
    names = [debt.get("node_key"), node_stem, meta.get("title"), meta.get("topic"),
             heading.group(1) if heading else None]
    usable, ignored = usable_terms(terms, names)
    lowered = body.lower()
    for term in usable:
        if term.lower() in lowered:
            return verdict(True, "the node body holds the term %r" % term)

    why = "nothing traces this update to the debt"
    if ignored:
        why += "; ignored term(s), too short or naming the node itself: %s" % (
            ", ".join(repr(term) for term in ignored))
    return verdict(False, why)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Does this tree-node update pay this knowledge debt? (debt JSON on stdin)")
    parser.add_argument("--node-file", required=True,
                        help="the node's .md file; a virtual world/ path is resolved")
    parser.add_argument("--term", action="append", default=[],
                        help="a word or phrase naming the owed fact (repeatable)")
    args = parser.parse_args(argv)
    try:
        debt = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(debt, dict):
            raise ValueError("the debt must be a JSON object")
        path = Path(resolve_file_path(args.node_file))
        result = judge(debt, path.read_text(encoding="utf-8"), path.stem, args.term)
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as exc:
        print("debt-attribution: cannot judge: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
