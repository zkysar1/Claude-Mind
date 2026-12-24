#!/usr/bin/env python3
"""apply_goal_done.py -- close insight-trigger-sweep's "Apply:" goals once what they point to is done.

g-353-13636 (the owner's go, 2026-12-02: "making the automatic 'Apply:' goals close themselves once
the review or post they point to is done"). Folds g-115-16731 (a post answered as moot still
converts), g-115-10947 (the moot triage-aged-triggers pile) and, for the sweep's Apply goals,
g-115-14880 (a sweep-filed goal states no bar: this module IS the bar, and each close names it).

THE QUESTION. The sweep files "Apply: <verb> ..." (origin_signal insight_trigger:<msg-id>) from a
board post addressed to someone. The goal is a chore mirror of that ask. It is DONE when the board
says the ask was taken up, so every rule below reads the BOARD, never the goal's own notes:

  D  disposed    the addressee disposed of the post: a HANDLED receipt (board.md "SHOWN vs
                 HANDLED", the reader's own disposition) or a reply to it, from a session that is
                 NOT the asker's. A named addressee (a roster agent, <agent>-<hex8> or
                 <agent>-desktop-seat, which read as that agent, or any other bare name, on the
                 roster or not: a peer deployment's agent posts unqualified) must be the one that
                 disposed. Only a role-shaped name (<goal-id>-holder, a ...-seat or ...-reviewer
                 name) is satisfied by any non-asker session. Several addressees: every named one
                 must have disposed. A reply that names THIS goal is a pointer to the chore
                 ("Tracked as g-..."), and a reply that itself asks the post's addressee to act is a
                 follow-up ask, so neither is a disposition (nor is the HANDLED receipt its author
                 wrote by replying).
  T  target      the post's affects:<goal> tag names a goal that is terminal: nothing left to apply
                 (the filing-time rule of the sweep, read again after filing).
  M  members     a triage-aged-triggers digest ("decide: file the work, or reply that it is moot")
                 whose every carried trigger is disposed: it has an Apply goal (the work was
                 filed), or its own D, or its own T. A digest that carries no ids is never M.
                 The carried triggers are its own post's AND those of the digests grooming merged
                 or the filing gate folded into it (carried_trigger_ids on its progress_note): a
                 survivor is not done while any of them is open (g-353-13722).

DECISION PER KIND (live open population 2026-12-03: 338 sweep-filed goals). An ANSWER kind asks for an
answer or a judgment (ANSWER_KINDS below), so its work is the addressee's reply: a reply OR a HANDLED
receipt from the addressee is a disposition (D).
  review-verdict 102, code-review 13, review 11, independent-review 8, review-addendum
                 D, T.  The verdict post is the work product; "take it up" is answered by the
                 consumer's reply or receipt. NOT YET: a merged or closed PR (102 of 135 review-family
                 goals carry one pr-N tag and only a lower-case repo name, so the repo needs a
                 resolver; a follow-up of g-353-13636).
  correction 73, addendum, amend, re-scope 5, re-prioritize 2
                 D, T.  A correction is informational; the addressee's reply or receipt is the
                 acknowledgment. One nobody answered stays open: silence is not done.
  acknowledge, reply, answer, answer-question
                 D, T.
  triage-aged-triggers 40
                 D, T, M.  The digest's own wording ("file the work, or reply that it is moot") makes
                 the addressee's reply the answer.
Every OTHER verb names work to be done (a fix, a run, a placement, a turn). A reply alone can be an
acknowledgment and a receipt alone a bulk read, so D needs BOTH from the addressee, and T still
applies. A verb joins ANSWER_KINDS after a measurement, never by a per-goal exception.

WHAT IS NEVER TOUCHED. A goal that is claimed or in-progress; a protect_class goal (a groom
verdict never closes one moot, g-115-16729); a pending HIGH goal (groom-demote refuses a HIGH,
g-353-65); a goal whose source post is not on the board; a goal with no evidence. Detection lanes
(alert-email, failing_test, drift_detected, ... invariant I3 of the g-353-56 goal-intake design)
are not insight_trigger origins and never enter the slate.

HOW A CLOSE IS WRITTEN. Never a status write. A candidate (94 percent of the open population) goes
through groom-verdict.sh --verdict close-moot, the candidate tier's ledgered close; a pending,
unclaimed, non-HIGH goal is parked first with groom-demote.sh and then closed the same way. Both
carry the evidence line as --evidence, which lands in the record's outcome_note and the tier's
ledger. Before the first close a run writes an archive receipt (the pre-close records, count,
bytes, sha256) and reads it back; a close the receipt cannot cover is not made.

Exit: 0 (a plan, or every attempted close landed) | 1 a close failed, or the archive receipt could not be
written (nothing was closed) | 2 usage | 3 the board or the goal queue could not be read (nothing was closed).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from _runtime_bash import bash_cmd  # guard-580: a bare "bash" argv can be the WSL stub on win32
from gates.detector_repeat import carried_trigger_ids  # the notes a survivor's carried triggers are read back from

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent

SOURCE_GOAL = "g-353-13636"
ORIGIN_PREFIX = "insight_trigger:"
OOW_TAG_PREFIX = "insight-trigger-out-of-window:"
OPEN_STATUSES = ("candidate", "pending", "in-progress")
TERMINAL_STATUSES = frozenset({"completed", "skipped", "expired", "decomposed", "superseded"})
#: closes one run may make. The one-time pass raises it; a sweep tick keeps the default.
DEFAULT_CAP = 10

APPLY_TITLE_RE = re.compile(r"^Apply:\s+(\S+)")
MSG_ID_RE = re.compile(r"msg-\d{8}-\d{6}-[a-z0-9][a-z0-9-]*-\d+")
GOAL_ID_RE = re.compile(r"^g-\d+-\d+$")
REQ_TAG_RE = re.compile(r"^requires_action_by:(.+)$")
AFFECTS_TAG_RE = re.compile(r"^affects:(g-\d+-\d+)$")
#: <agent>-<8 hex> is a session of that agent; the seat words name its desktop or reducer session
SESSION_ALIAS_RE = re.compile(r"^([a-z]+)-(?:[0-9a-f]{8}|desktop-seat|reducer|seat|loop|main)$")
#: a name for a function filled by whichever session holds it (a goal's holder, a seat, a reviewer),
#: never for one agent. Every other name is an agent, on this roster or not.
ROLE_SHAPE_RE = re.compile(r"-(?:holder|seat|reviewer)$")

DIGEST_KINDS = frozenset({"triage-aged-triggers"})
#: verbs whose ask is an answer or a judgment: the addressee's reply or its receipt IS the work
ANSWER_KINDS = frozenset({
    "review-verdict", "code-review", "independent-review", "review", "review-addendum", "review-result",
    "correction", "addendum", "amend", "re-scope", "re-prioritize",
    "acknowledge", "reply", "answer", "answer-question", "triage-aged-triggers",
})

HELD_CLAIMED = "claimed-or-in-progress"
HELD_PROTECTED = "protect_class"
HELD_HIGH_PENDING = "high-pending-cannot-be-demoted"
HELD_NO_POST = "no-source-post-on-board"
HELD_NO_EVIDENCE = "no-evidence"
HELD_OTHER_AGENT = "disposed-only-by-another-agent"
HELD_PARTIAL = "not-every-addressee-disposed"
HELD_NEEDS_BOTH = "work-kind-needs-reply-and-receipt"
HELD_DIGEST_OPEN = "digest-member-not-disposed"
HELD_CAP = "over-the-cap-this-run"


# --- kinds ----------------------------------------------------------------------------------

def apply_kind(title):
    """The verb of an "Apply: <verb> ..." title, else None."""
    m = APPLY_TITLE_RE.match(title or "")
    return m.group(1) if m else None


def kind_class(kind):
    """"answer" when the verb asks for an answer or a judgment, else "work"."""
    return "answer" if kind in ANSWER_KINDS else "work"


def source_msg_id(goal):
    """The board post a sweep-filed Apply goal came from, else None."""
    origin = str(goal.get("origin_signal") or "")
    if not origin.startswith(ORIGIN_PREFIX):
        return None
    mid = origin[len(ORIGIN_PREFIX):].strip()
    return mid if MSG_ID_RE.fullmatch(mid) else None


def is_sweep_apply_goal(goal):
    return bool(apply_kind(goal.get("title")) and source_msg_id(goal))


# --- the board ------------------------------------------------------------------------------

class BoardIndex:
    """What the board holds about a set of msg ids: the posts, the replies to them, and the HANDLED
    receipts. Built from the files, never from a cache of the sweep's own."""

    def __init__(self):
        self.posts = {}
        self.post_file = {}
        self.replies = {}
        self.handled = {}
        self.scanned = []
        self.unreadable = []
        self.archive_scanned = False


def _scan_file(path, wanted, idx):
    is_reads = path.name.endswith("-reads.jsonl")
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError as e:
        idx.unreadable.append({"path": str(path), "error": str(e)})
        return
    idx.scanned.append(path.name)
    with fh:
        for line in fh:
            if "msg-" not in line:
                continue
            if not (set(MSG_ID_RE.findall(line)) & wanted):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            if is_reads:
                if rec.get("kind") == "handled" and rec.get("msg_id") in wanted:
                    idx.handled.setdefault(rec["msg_id"], []).append(rec)
                continue
            rid = rec.get("id")
            if rid in wanted and rid not in idx.posts:
                idx.posts[rid] = rec
                idx.post_file[rid] = path.name
            parent = rec.get("reply_to")
            if parent in wanted and rid:
                bucket = idx.replies.setdefault(parent, {})
                bucket.setdefault(rid, rec)


def load_board_index(board_dir, wanted, idx=None, archive="auto"):
    """Scan every live channel file, segment and reads file under board_dir for ids in wanted.
    The archives are read only when a wanted post was not found live (archive="auto"), or always
    (archive="always"): they are 46 MB for the findings channel and old posts are rare here."""
    wanted = set(wanted)
    idx = idx or BoardIndex()
    board = Path(board_dir)
    live = sorted(p for p in board.glob("*.jsonl") if not p.name.endswith("-archive.jsonl"))
    for p in live:
        _scan_file(p, wanted, idx)
    missing = [m for m in wanted if m not in idx.posts]
    if archive == "always" or (archive == "auto" and missing and not idx.archive_scanned):
        for p in sorted(board.glob("*-archive.jsonl")):
            _scan_file(p, wanted, idx)
        idx.archive_scanned = True
    return idx


# --- who must have disposed -----------------------------------------------------------------

def _agent_of(name):
    return str(name or "").split("@", 1)[0].strip().lower()


def addressees_of(post, roster):
    """[{"kind": "agent"|"role", "agent": name|None, "tag": raw}] from the post's
    requires_action_by tags. A role is a role-shaped name only (ROLE_SHAPE_RE). Any other name is an
    agent whose OWN disposition is required, on the roster or not: a peer deployment's agent posts
    unqualified, so an off-roster bare name is not a role, and a typo or a retired name never
    disposes, which holds the goal (the safe side)."""
    out = []
    for tag in post.get("tags") or []:
        m = REQ_TAG_RE.match(str(tag))
        if not m:
            continue
        raw = m.group(1).strip()
        base = _agent_of(raw)
        if base in roster:
            out.append({"kind": "agent", "agent": base, "tag": raw})
            continue
        sm = SESSION_ALIAS_RE.match(base)
        if sm and sm.group(1) in roster:
            out.append({"kind": "agent", "agent": sm.group(1), "tag": raw})
            continue
        if ROLE_SHAPE_RE.search(base):
            out.append({"kind": "role", "agent": None, "tag": raw})
            continue
        out.append({"kind": "agent", "agent": sm.group(1) if sm else base, "tag": raw})
    return out


def _asks_of(rec):
    """The names a record's requires_action_by tags ask to act (qualifier stripped, lower-cased)."""
    out = set()
    for tag in rec.get("tags") or []:
        m = REQ_TAG_RE.match(str(tag))
        if m:
            out.add(_agent_of(m.group(1)))
    return out


def _is_asker(post, sid, agent):
    """Is this session the asker's? Session ids decide; an unknown session falls back to the agent
    name, so a self-disposition can never count by omission."""
    asker_sid = str(post.get("session_id") or "")
    if sid and asker_sid:
        return sid == asker_sid
    return _agent_of(agent) == _agent_of(post.get("author"))


def disposers(post, idx, goal_id=None):
    """Every disposition of the post from a session that is not the asker's:
    [{"via": "handled"|"reply", "agent", "sid", "at", "ref"}]."""
    mid = post.get("id")
    asked = _asks_of(post)
    replies, reask_sids = [], set()
    for rid, rep in sorted(idx.replies.get(mid, {}).items()):
        sid = str(rep.get("session_id") or "")
        if _is_asker(post, sid, rep.get("author")):
            continue
        if goal_id and goal_id in str(rep.get("text") or ""):
            continue  # names this chore: a pointer to it, not a disposition of the post
        if asked & _asks_of(rep):
            # the reply asks the post's own addressee to act: a follow-up ask, not an answer. Replying
            # also writes the replier's HANDLED receipt, so that receipt is dropped with it.
            if sid:
                reask_sids.add(sid)
            continue
        replies.append((rid, rep, sid))
    out = []
    for row in idx.handled.get(mid, []):
        sid = str(row.get("reader_sid") or "")
        if _is_asker(post, sid, row.get("reader_agent")) or (sid and sid in reask_sids):
            continue
        out.append({"via": "handled", "agent": _agent_of(row.get("reader_agent")), "sid": sid,
                    "at": row.get("read_at"), "ref": None})
    for rid, rep, sid in replies:
        out.append({"via": "reply", "agent": _agent_of(rep.get("author")), "sid": sid,
                    "at": rep.get("timestamp"), "ref": rid,
                    "type": rep.get("type"), "tags": list(rep.get("tags") or [])})
    return out


def disposition_verdict(post, idx, roster, goal_id=None, strict=False):
    """(done, evidence lines, held reason or None) for rule D on one post. strict (a work kind)
    needs a reply AND a HANDLED receipt where an answer kind needs either."""
    addressees = addressees_of(post, roster)
    found = disposers(post, idx, goal_id)
    if not found:
        return False, [], HELD_NO_EVIDENCE
    concrete = sorted({a["agent"] for a in addressees if a["kind"] == "agent"})
    roles = [a for a in addressees if a["kind"] == "role"]
    if not concrete and not roles:
        # no requires_action_by tag survives on the post: the sweep never files one, but a hand-made
        # fixture or an edited post can lack it, and an unaddressed disposition proves nothing
        return False, [], HELD_NO_EVIDENCE
    by_agent = {}
    for d in found:
        by_agent.setdefault(d["agent"], []).append(d)
    missing = [a for a in concrete if a not in by_agent]
    if missing:
        return False, [], (HELD_OTHER_AGENT if len(missing) == len(concrete) else HELD_PARTIAL)
    # whose dispositions count: each concrete addressee's own, or anyone's when only roles are addressed
    counted = [d for d in found if not concrete or d["agent"] in concrete]
    if strict:
        groups = [by_agent[a] for a in concrete] if concrete else [counted]
        if any({"reply", "handled"} - {d["via"] for d in grp} for grp in groups):
            return False, [], HELD_NEEDS_BOTH
    lines = []
    for d in counted:
        sid8 = (d["sid"] or "")[:8] or "unknown-session"
        if d["via"] == "handled":
            lines.append("HANDLED by %s at %s (session %s, not the asker's)" % (d["agent"], d["at"], sid8))
        else:
            tags = "|".join(d.get("tags") or [])[:60]
            lines.append("reply %s by %s at %s (type %s, tags %s)" % (d["ref"], d["agent"], d["at"],
                                                                        d.get("type"), tags))
    return True, lines[:4], None


# --- classification -------------------------------------------------------------------------

def carried_ids(post):
    """The trigger ids a triage-aged-triggers digest carries."""
    out = []
    for tag in post.get("tags") or []:
        tag = str(tag)
        if tag.startswith(OOW_TAG_PREFIX):
            cid = tag[len(OOW_TAG_PREFIX):].strip()
            if MSG_ID_RE.fullmatch(cid) and cid not in out:
                out.append(cid)
    return out


def affects_of(post):
    for tag in post.get("tags") or []:
        m = AFFECTS_TAG_RE.match(str(tag))
        if m:
            return m.group(1)
    return None


def _member_disposed(cid, idx, roster, status_of, apply_by_mid):
    """(True, how) when a digest's carried trigger is disposed, else (False, why)."""
    filed = apply_by_mid.get(cid) or []
    if filed:
        return True, "work filed as %s" % ",".join(sorted(g["id"] for g in filed)[:3])
    post = idx.posts.get(cid)
    if post is None:
        return False, "post not on the board"
    done, lines, _held = disposition_verdict(post, idx, roster)
    if done:
        return True, lines[0]
    target = affects_of(post)
    if target:
        st = status_of(target)
        if st in TERMINAL_STATUSES:
            return True, "affects %s is %s" % (target, st)
    return False, "no disposition"


def classify(goal, idx, roster, status_of, apply_by_mid):
    """One goal -> a verdict dict. closable is True only with evidence AND a close path; held says
    why not, always."""
    gid = goal.get("id")
    kind = apply_kind(goal.get("title")) or "?"
    mid = source_msg_id(goal)
    status = goal.get("status")
    v = {"goal_id": gid, "status": status, "priority": goal.get("priority"), "kind": kind,
         "kind_class": kind_class(kind), "msg_id": mid, "basis": None, "evidence": [], "closable": False,
         "held": None, "closer": None, "channel": idx.post_file.get(mid)}
    if goal.get("claimed_by") or status == "in-progress":
        v["held"] = HELD_CLAIMED
        return v
    if str(goal.get("protect_class") or "").strip():
        v["held"] = HELD_PROTECTED
        return v
    if status == "pending" and str(goal.get("priority") or "").upper() == "HIGH":
        v["held"] = HELD_HIGH_PENDING
        return v
    post = idx.posts.get(mid)
    if post is None:
        v["held"] = HELD_NO_POST
        return v

    held = HELD_NO_EVIDENCE
    done, lines, why = disposition_verdict(post, idx, roster, goal_id=gid, strict=v["kind_class"] == "work")
    if done:
        v.update(basis="disposed", evidence=lines)
    else:
        held = why or HELD_NO_EVIDENCE
        target = affects_of(post)
        st = status_of(target) if target else None
        if st in TERMINAL_STATUSES:
            v.update(basis="target-terminal", evidence=["affects %s is %s" % (target, st)])
        elif kind in DIGEST_KINDS:
            members = carried_ids(post)
            members += [c for c in carried_trigger_ids(goal.get("progress_note")) if c not in members]
            if members:
                rows = [(cid,) + _member_disposed(cid, idx, roster, status_of, apply_by_mid)
                        for cid in members]
                if all(ok for _cid, ok, _how in rows):
                    v.update(basis="digest-members",
                             evidence=["%d of %d carried triggers disposed: %s" % (
                                 len(rows), len(rows),
                                 "; ".join("%s (%s)" % (cid, how) for cid, _ok, how in rows[:3]))])
                else:
                    held = HELD_DIGEST_OPEN
    if not v["basis"]:
        v["held"] = held
        return v
    v["closable"] = True
    v["closer"] = "close-moot" if status == "candidate" else "demote+close-moot"
    return v


def evidence_note(v):
    """The one line --evidence carries onto the record: which rule, which post, what was seen."""
    return ("Apply self-close (%s): %s. Source post %s (%s), kind %s. %s" % (
        SOURCE_GOAL, v["basis"], v["msg_id"], v.get("channel") or "board", v["kind"],
        "; ".join(v["evidence"])))[:900]


# --- the goal queue -------------------------------------------------------------------------

def _rt_query(params):
    """Rows of GET /v1/aspirations/query, one list, from the daemon."""
    import _rt  # noqa: PLC0415 - lazy: tests inject query and never import the daemon client
    raw = _rt.rt_call("GET", "/v1/aspirations/query", query=params)
    rows = json.loads(raw)
    if not isinstance(rows, list):
        raise RuntimeError("aspirations query answered a %s, not a list" % type(rows).__name__)
    return rows


def list_apply_goals(query=None):
    """Every sweep-filed Apply goal of the world queue, any status."""
    rows = (query or _rt_query)({"title_contains": "Apply:", "full": "true"})
    return [g for g in rows if isinstance(g, dict) and g.get("source", "world") == "world"
            and is_sweep_apply_goal(g)]


def make_status_of(query=None):
    cache = {}

    def status_of(goal_id):
        if not goal_id or not GOAL_ID_RE.match(goal_id):
            return None
        if goal_id not in cache:
            try:
                rows = (query or _rt_query)({"goal_field_name": "id", "goal_field_value": goal_id})
                hit = next((r for r in rows if isinstance(r, dict) and (r.get("goal_id") or r.get("id")) == goal_id), None)
                cache[goal_id] = hit.get("status") if hit else None
            except Exception:  # noqa: BLE001 - an unreadable target is "unknown", never "terminal"
                cache[goal_id] = None
        return cache[goal_id]
    return status_of


def default_roster():
    try:
        from _agents import get_active_agents  # noqa: PLC0415
        names = {_agent_of(n) for n in get_active_agents() if str(n).strip()}
        if names:
            return names
    except Exception:  # noqa: BLE001
        pass
    from _paths import agents_root  # noqa: PLC0415
    root = agents_root()
    return {p.name for p in root.iterdir() if p.is_dir()} if root.is_dir() else set()


def default_board_dir():
    from _paths import WORLD_DIR  # noqa: PLC0415
    return Path(WORLD_DIR) / "board"


def default_receipt_root():
    from _paths import WORLD_DIR  # noqa: PLC0415
    return Path(WORLD_DIR) / "audit-reports" / "apply-self-close"


# --- plan -----------------------------------------------------------------------------------

def plan(goals, idx, roster, status_of):
    """Classify every open sweep-filed Apply goal. goals is the full list (any status): the
    terminal ones feed the digest rule's "work was filed" test."""
    apply_by_mid = {}
    for g in goals:
        mid = source_msg_id(g)
        if mid:
            apply_by_mid.setdefault(mid, []).append(g)
    return [classify(g, idx, roster, status_of, apply_by_mid)
            for g in goals if g.get("status") in OPEN_STATUSES]


def collect_index(goals, board_dir, archive="auto"):
    """The board index for these goals' source posts, plus the posts a digest among them carries."""
    wanted = {source_msg_id(g) for g in goals if source_msg_id(g)}
    idx = load_board_index(board_dir, wanted, archive=archive)
    carried = set()
    for g in goals:
        if apply_kind(g.get("title")) in DIGEST_KINDS:
            post = idx.posts.get(source_msg_id(g))
            if post:
                carried.update(carried_ids(post))
                carried.update(carried_trigger_ids(g.get("progress_note")))
    carried -= wanted
    if carried:
        load_board_index(board_dir, carried, idx=idx, archive=archive)
    return idx


def summarize(verdicts):
    out = {"considered": len(verdicts), "closable": 0, "held": {}, "by_kind": {}, "by_class": {},
           "by_basis": {}, "by_status": {}}
    for v in verdicts:
        out["by_status"][v["status"]] = out["by_status"].get(v["status"], 0) + 1
        if v["closable"]:
            out["closable"] += 1
            out["by_kind"][v["kind"]] = out["by_kind"].get(v["kind"], 0) + 1
            out["by_class"][v["kind_class"]] = out["by_class"].get(v["kind_class"], 0) + 1
            out["by_basis"][v["basis"]] = out["by_basis"].get(v["basis"], 0) + 1
        else:
            out["held"][v["held"]] = out["held"].get(v["held"], 0) + 1
    return out


# --- the close ------------------------------------------------------------------------------

def default_runner(argv, timeout=900):
    proc = subprocess.run(argv, cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _demote_argv(gid, note):
    return bash_cmd("core/scripts/groom-demote.sh", "--goal", gid, "--evidence", note, "--source", "world")


def _close_argv(gid, note):
    return bash_cmd("core/scripts/groom-verdict.sh", "--goal", gid, "--verdict", "close-moot",
                    "--evidence", note, "--source", "world")


def close_goal(v, runner):
    """Make one close. A pending goal is parked first (the tier's own sanctioned step), then closed
    moot. Exit 0 is landed; 7 is a landed verdict whose follow-up leg did not confirm."""
    note = evidence_note(v)
    if v["closer"] == "demote+close-moot":
        rc, out = runner(_demote_argv(v["goal_id"], note))
        if rc not in (0, 7):
            return {"goal_id": v["goal_id"], "ok": False, "stage": "demote", "rc": rc, "out": out[-300:]}
    rc, out = runner(_close_argv(v["goal_id"], note))
    return {"goal_id": v["goal_id"], "ok": rc in (0, 7), "stage": "close-moot", "rc": rc,
            "partial": rc == 7, "out": out[-300:]}


class ReceiptError(RuntimeError):
    """The pre-close archive could not be written or did not read back: no close follows."""


def write_receipt(slate, goals_by_id, receipt_root, now=None):
    """Archive the pre-close records of the goals about to be closed, then read the archive back.
    Returns the receipt directory. Raises ReceiptError when the archive cannot be made or the
    read-back disagrees: no close follows. Two passes in one second get distinct directories."""
    now = now or datetime.datetime.now()
    stamp = now.strftime("%Y%m%dT%H%M%S")
    base = Path(receipt_root)
    base.mkdir(parents=True, exist_ok=True)
    root = None
    for n in range(1, 100):
        cand = base / ("apply-self-close-" + stamp + ("" if n == 1 else "-%d" % n))
        try:
            cand.mkdir(exist_ok=False)
        except FileExistsError:
            continue   # never share, and never overwrite, an earlier pass's receipt
        root = cand
        break
    if root is None:
        raise ReceiptError("no free receipt directory under %s for %s" % (base, stamp))
    lines = [json.dumps(goals_by_id[v["goal_id"]], sort_keys=True) for v in slate]
    body = ("\n".join(lines) + "\n").encode("utf-8")
    (root / "goals-before.jsonl").write_bytes(body)
    (root / "slate.json").write_text(json.dumps(slate, indent=2, sort_keys=True), encoding="utf-8")
    receipt = {
        "what": "pre-close records of the Apply goals apply_goal_done.py (%s) planned to close; "
                "outcomes.json says which landed" % SOURCE_GOAL,
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(slate),
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "goal_ids": [v["goal_id"] for v in slate],
        "restore": ("Each goal stays in the store, closed skipped with an outcome_note naming its evidence; "
                    "goals-before.jsonl holds the record as it read before. To reopen one: "
                    "groom-verdict.sh cannot promote a skipped goal, so set status back to the status "
                    "recorded here with aspirations-update-goal.sh --source world <id> status <status> "
                    "and clear completed_at. Do not restore by rewriting the aspirations store."),
    }
    (root / "RECEIPT.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    back = (root / "goals-before.jsonl").read_bytes()
    if hashlib.sha256(back).hexdigest() != receipt["sha256"] or len(back) != receipt["bytes"] \
            or len(back.splitlines()) != receipt["count"]:
        raise ReceiptError("archive read-back disagrees with the receipt in %s: nothing was closed" % root)
    return root


def self_close_pass(*, dry_run=False, cap=DEFAULT_CAP, board_dir=None, receipt_root=None, query=None,
                    runner=None, roster=None, now=None, only_goals=None, budget_s=None):
    """Plan, and unless dry_run close up to cap goals. Returns a summary dict; never raises on a
    close that fails (it is counted), raises only when nothing could be read. budget_s bounds the
    time a caller waits: no close STARTS once that many seconds have passed (the first always does),
    and a goal it left is counted as not_attempted for the next pass. A close takes about 15 s, since
    the candidate tier moves the goal and writes its ledger."""
    goals = list_apply_goals(query)
    board = Path(board_dir) if board_dir else default_board_dir()
    idx = collect_index(goals, board)
    roster = roster if roster is not None else default_roster()
    verdicts = plan(goals, idx, roster, make_status_of(query))
    if only_goals:
        verdicts = [v for v in verdicts if v["goal_id"] in set(only_goals)]
    result = summarize(verdicts)
    result.update(mode="dry-run" if dry_run else "apply", cap=cap, closed=0, failed=0, partial=0,
                  not_attempted=0, budget_s=budget_s,
                  receipt=None, unreadable_board_files=len(idx.unreadable),
                  archive_scanned=idx.archive_scanned, board_files_scanned=len(idx.scanned))
    slate = [v for v in verdicts if v["closable"]]
    over = slate[cap:] if cap is not None else []
    slate = slate[:cap] if cap is not None else slate
    if over:
        result["held"][HELD_CAP] = len(over)
        result["closable_over_cap"] = len(over)
    result["slate"] = [{"goal_id": v["goal_id"], "kind": v["kind"], "basis": v["basis"],
                        "closer": v["closer"], "evidence": v["evidence"][:2]} for v in slate]
    if dry_run or not slate:
        return result
    by_id = {g["id"]: g for g in goals}
    try:
        root = write_receipt(slate, by_id, receipt_root or default_receipt_root(), now=now)
    except OSError as e:   # a full disk or a read-only root is a receipt failure, not an unreadable board
        raise ReceiptError("receipt not written: %r" % (e,)) from e
    result["receipt"] = str(root)
    run = runner or default_runner
    outcomes = []
    started = time.monotonic()
    for v in slate:
        if budget_s is not None and outcomes and time.monotonic() - started >= budget_s:
            result["not_attempted"] += 1
            continue
        try:
            out = close_goal(v, run)
        except Exception as e:  # noqa: BLE001 - one failed close must not strand the rest
            out = {"goal_id": v["goal_id"], "ok": False, "stage": "exception", "rc": None, "out": repr(e)[:300]}
        outcomes.append(out)
        if out["ok"]:
            result["closed"] += 1
            result["partial"] += 1 if out.get("partial") else 0
        else:
            result["failed"] += 1
    result["outcomes"] = outcomes
    try:
        (root / "outcomes.json").write_text(json.dumps(outcomes, indent=2), encoding="utf-8")
    except OSError:
        pass
    return result


# --- CLI ------------------------------------------------------------------------------------

def _line(result):
    held = ", ".join("%s=%d" % (k, n) for k, n in sorted(result["held"].items())) or "none"
    return ("[apply-goal-done] mode=%s considered=%d closable=%d closed=%d failed=%d not_attempted=%d cap=%s | "
            "held: %s | by_class=%s" % (result["mode"], result["considered"], result["closable"], result["closed"],
                                        result["failed"], result["not_attempted"], result["cap"], held,
                                        json.dumps(result["by_class"], sort_keys=True)))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Close the sweep's Apply goals whose source post is done.")
    ap.add_argument("--apply", action="store_true", help="make the closes (default: a dry run, plan only)")
    ap.add_argument("--cap", type=int, default=DEFAULT_CAP, help="most closes this run (default %d)" % DEFAULT_CAP)
    ap.add_argument("--goal", action="append", default=None, help="limit the plan to this goal id (repeatable)")
    ap.add_argument("--budget-s", type=float, default=None,
                    help="start no new close after this many seconds (the first always starts)")
    ap.add_argument("--board-dir", default=None)
    ap.add_argument("--receipt-root", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="print the evidence line of every closable goal")
    args = ap.parse_args(argv)
    if args.cap is not None and args.cap < 0:
        ap.error("--cap must be >= 0")
    try:
        result = self_close_pass(dry_run=not args.apply, cap=args.cap, board_dir=args.board_dir,
                                 receipt_root=args.receipt_root, only_goals=args.goal, budget_s=args.budget_s)
    except ReceiptError as e:
        print("[apply-goal-done] the pre-close archive failed, so nothing was closed: %s" % (e,), file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001
        print("[apply-goal-done] could not read the board or the goal queue: %r" % (e,), file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(_line(result))
        if result.get("receipt"):
            print("  receipt: %s" % result["receipt"])
        if args.verbose:
            for s in result["slate"]:
                print("  CLOSABLE %s kind=%s basis=%s via %s: %s" % (
                    s["goal_id"], s["kind"], s["basis"], s["closer"], " | ".join(s["evidence"])))
        for o in result.get("outcomes", []):
            if not o["ok"]:
                print("  FAILED %s at %s rc=%s: %s" % (o["goal_id"], o["stage"], o["rc"], o["out"].strip()[:200]))
    return 1 if result.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
