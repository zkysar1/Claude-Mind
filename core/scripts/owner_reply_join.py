#!/usr/bin/env python3
"""owner_reply_join.py — tie an owner's reply to the goals its quoted digest lists ().

The drain files an owner's reply as a directive goal. This helper then reads the
UNSTRIPPED reply, takes the goal ids the quoted digest lists as numbered items
(`gates.owner_reply_filed.named_goal_ids`), and appends a pointer note to each
one that is still open, so the owner-facing digests stop asking again and the
census can read the goal as answered. It closes, completes and unassigns
nothing (guard-5063).

    owner-reply-join.sh --directive <goal-id> --text-file <unstripped reply> \\
                        [--manifest-stem <stem>] [--dry-run]

It reads the DIRECTIVE first and refuses (rc 3) when it is not on the goal
store: a pointer to a directive that never landed would leave a question
unasked for good. Everything is written through `goal-field-append.sh`, whose
marker makes a re-run a no-op (`changed:false`), so a retry after a partial
failure is safe.

Output: one JSON document on stdout, ids and counts only.
  named             goal ids the quoted digest lists, first-seen order
  mentioned_only    goal ids quoted in the reply that no item lists: NEVER written to.
                    A digest in a shape this does not read shows up here instead of as
                    a clean no-op, so `named: []` with a non-empty list is a finding
  annotated         pointer note written                       (changed: true)
  already           pointer for this directive already there   (changed: false)
  skipped_terminal  goal is no longer open: nothing to tell
  not_found         id is in no goal store (closed and evicted, or never real)
  failed            a read or a write failed: the join is INCOMPLETE for these
  would_annotate    dry run only: what a real run would write
Exit: 0 every named goal is accounted for; 1 at least one in `failed`;
2 usage; 3 the directive itself is not on the goal store (nothing written).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
from aspirations import TERMINAL_GOAL_STATUSES, VALID_GOAL_STATUSES  # noqa: E402  (the owner of the status sets)
from gates.owner_reply_filed import marker_for, named_goal_ids, quoted_goal_ids  # noqa: E402  (the one shape, shared with the readers)

# aspirations-query.sh requires a status filter, so every status is named rather
# than guessing the goal's current one (the same derivation goal-field-append.py makes).
ALL_STATUSES = ",".join(sorted(VALID_GOAL_STATUSES))

RC_OK, RC_PARTIAL, RC_USAGE, RC_NO_DIRECTIVE = 0, 1, 2, 3

NOTE = (
    "OWNER REPLY FILED as directive {directive}{manifest}. The owner replied to a digest "
    "that lists this goal, and that reply is filed and being worked from. The user digests "
    "leave this goal off while it stays open, and the census reads it as answered, owing "
    "only its close. This note closes nothing: an agent closes the goal after working "
    "from the reply (guard-5063)."
)


def _run(argv, stdin_text=None):
    return subprocess.run(argv, capture_output=True, cwd=str(PROJECT_ROOT),
                          input=None if stdin_text is None else stdin_text.encode("utf-8"))


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def _query_error_code(res) -> str:
    """The `error` code aspirations-query.sh printed on a non-zero exit, or ""."""
    for stream in (res.stderr, res.stdout):
        text = _text(stream)
        start = text.find("{")
        try:
            doc = json.loads(text[start:]) if start >= 0 else None
        except ValueError:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("error"), str):
            return doc["error"]
    return ""


def read_rows(goal_id: str):
    """(rows, error): every record `goal_id` has on the goal store, default projection.

    A query that matches nothing EXITS NON-ZERO with `agent_queue_unverified_empty`
    ("not a verified absence", never "never existed"). For this helper that is an
    empty result and not a failed read: a goal closed 72 h ago has left the store,
    a reply quoting it is ordinary, and there is no record to write to either way.
    It is reported as `not_found` (unverified) so it stays visible without making
    every drain run read as a partial failure.
    """
    res = _run(bash_cmd(SCRIPTS / "aspirations-query.sh", "--goal-status", ALL_STATUSES,
                        "--goal-field", "id", goal_id))
    if res.returncode != 0:
        if _query_error_code(res) == "agent_queue_unverified_empty":
            return [], None
        return None, "read rc=%d: %s" % (res.returncode, _text(res.stderr).strip()[:300])
    out = _text(res.stdout)
    starts = [i for i in (out.find("["), out.find("{")) if i >= 0]
    try:
        parsed = json.loads(out[min(starts):]) if starts else None
    except ValueError:
        parsed = None
    if not isinstance(parsed, list):
        return None, "read returned no JSON list"
    return [r for r in parsed if isinstance(r, dict)], None


def append_pointer(goal_id: str, source: str, directive: str, note: str):
    """(changed, error): append `note` to the goal's progress_note under the directive's marker."""
    res = _run(bash_cmd(SCRIPTS / "goal-field-append.sh", "--source", source, goal_id,
                        "progress_note", marker_for(directive), "--value-stdin"), note)
    if res.returncode != 0:
        return None, "append rc=%d: %s" % (res.returncode, _text(res.stderr).strip()[:300])
    try:
        out = json.loads(_text(res.stdout))
    except ValueError:
        return None, "append returned unparseable output (rc=0): a write that cannot be read back is not a write"
    if not isinstance(out, dict) or out.get("ok") is not True:
        return None, "append did not report ok"
    return bool(out.get("changed")), None


def _status_of(row):
    """The row's status. An EVICTED goal reads back as a tombstone: `disposition: evicted`
    and the census bucket in `terminal_status`, with no `status` and no description (the
    record left the store; only the aspiration's census remembers the id)."""
    return row.get("status") or row.get("terminal_status")


def classify(rows):
    """('open', source, status) | ('terminal', None, status) | ('not_found', None, None) | ('ambiguous', None, None)."""
    if not rows:
        return "not_found", None, None
    live = [r for r in rows if _status_of(r) != "superseded"]
    if not live:
        return "terminal", None, "superseded"
    if len(live) > 1:
        return "ambiguous", None, None
    r = live[0]
    status = _status_of(r)
    # A tombstone is closed by construction. Read as open it carries no usable source, so every
    # reply that quotes a goal closed 72 h ago would fail the join (the 2026-11-09 replay did).
    if r.get("disposition") == "evicted" or status in TERMINAL_GOAL_STATUSES:
        return "terminal", None, status or "evicted"
    return "open", r.get("source"), status


def join(directive: str, text: str, manifest_stem: str = "", dry_run: bool = False,
         read=read_rows, append=append_pointer):
    """Run the join. `read` and `append` are the two seams the tests replace.

    Returns (report, rc). The directive is read FIRST and nothing is written when
    it is not an open-or-closed record on the store.
    """
    rows, err = read(directive)
    if err:
        return {"directive": directive, "error": "directive could not be read (%s): nothing written" % err}, RC_NO_DIRECTIVE
    kind = classify(rows)[0]
    if kind in ("not_found", "ambiguous"):
        return {"directive": directive, "error": "directive is %s on the goal store: nothing written" % kind}, RC_NO_DIRECTIVE
    ids = [g for g in named_goal_ids(text) if g != directive]
    note = NOTE.format(directive=directive,
                       manifest=(" (source manifest %s)" % manifest_stem) if manifest_stem else "")
    rep = {"directive": directive, "dry_run": dry_run, "named": ids,
           "mentioned_only": [g for g in quoted_goal_ids(text) if g not in ids and g != directive],
           "annotated": [], "already": [], "skipped_terminal": [], "not_found": [], "failed": [],
           "would_annotate": []}
    for gid in ids:
        rows, err = read(gid)
        if err:
            rep["failed"].append({"goal_id": gid, "error": err})
            continue
        kind, source, status = classify(rows)
        if kind == "not_found":
            rep["not_found"].append(gid)
        elif kind == "terminal":
            rep["skipped_terminal"].append({"goal_id": gid, "status": status})
        elif kind == "ambiguous":
            rep["failed"].append({"goal_id": gid, "error": "more than one live record: the target is ambiguous"})
        elif source not in ("world", "agent"):
            rep["failed"].append({"goal_id": gid, "error": "record carries no usable source: %r" % (source,)})
        elif dry_run:
            rep["would_annotate"].append({"goal_id": gid, "source": source, "status": status})
        else:
            changed, err = append(gid, source, directive, note)
            if err:
                rep["failed"].append({"goal_id": gid, "error": err})
            elif changed:
                rep["annotated"].append({"goal_id": gid, "source": source, "status": status})
            else:
                rep["already"].append({"goal_id": gid, "source": source, "status": status})
    return rep, (RC_PARTIAL if rep["failed"] else RC_OK)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="owner-reply-join.sh", description=__doc__.split("\n\n")[0])
    ap.add_argument("--directive", required=True, help="the directive goal id the reply was filed as")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--text-file", help="the UNSTRIPPED reply body (quoted history kept)")
    src.add_argument("--stdin", action="store_true", help="read the unstripped reply body from stdin")
    ap.add_argument("--manifest-stem", default="", help="the manifest's bare key, for provenance in the note")
    ap.add_argument("--dry-run", action="store_true", help="read and report; write nothing")
    args = ap.parse_args(argv)
    try:
        marker_for(args.directive)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return RC_USAGE
    text = sys.stdin.read() if args.stdin else Path(args.text_file).read_text(encoding="utf-8", errors="replace")
    rep, rc = join(args.directive, text, args.manifest_stem, args.dry_run)
    print(json.dumps(rep, indent=2))
    if rep.get("mentioned_only") and not rep.get("named"):
        print("owner-reply-join: the reply quotes %d goal id(s) but no numbered item lists one; nothing "
              "annotated (see mentioned_only)" % len(rep["mentioned_only"]), file=sys.stderr)
    if rc:
        print("owner-reply-join: rc=%d (%s)" % (rc, rep.get("error") or "%d goal(s) failed" % len(rep["failed"])),
              file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
