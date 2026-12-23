#!/usr/bin/env python3
"""human-blocked-defer-join.py — surface human_blocked defers whose condition has been met.

g-115-3156. The DEFER-CLEARING asymmetry, measured 2026-07-25 (foxtrot, g-115-3053):
defers are WRITTEN by the agent at block time but CLEARED only by a re-probe sweep.
Precheck's defer-recheck (0.5b.4) re-probes defers naming an AGENT-PROVISIONABLE
capability by running the canonical script; credential-defer-recheck (0.5b.9) handles
the credential class the same way. A `human_blocked` defer has NO script to probe --
the thing that satisfies it is a HUMAN MESSAGE arriving on a channel. Nothing joined
inbound messages against the defers they answer, so those defers were effectively
permanent until a human noticed by hand.

Cost of the gap, measured not inferred: the user granted the exact authorization at
14:23 via a relayed board directive naming the commit by SHA. Nothing cleared the
defer. ~8h later the approved work was still unshipped and the goal was ABSENT from
goal-selector's entire candidate list -- a deferred goal is not a candidate, so no
amount of looping would ever surface it. It also manufactured a spurious Investigate
in a second agent's queue (g-115-3118), which was correct about the mechanism and had
no way to see the work was authorized-but-defer-blocked.

DETECTIVE ONLY -- this script NEVER mutates a goal. That is a deliberate design
decision, not an unfinished half, and guard-1249 is the reason: "match the probe to
the DEFER'S PREMISE, not to the resource it names ... never batch-clear several defers
naming the same external resource on a single probe." A keyword join establishes that
a message MENTIONS a goal; it cannot establish that the message GRANTS that goal's
specific blocking condition. Deciding that is semantic judgment, so the sweep surfaces
evidence and a reader decides. The live population proves the hazard is not theoretical:
of 8 human_blocked defers on 2026-07-31, THREE named the same external resource
(`wsl2_localhost_relay_down` on one Studio host) -- exactly the batch-clear trap.
Sibling detective sweeps 0.5b.12 (blocked-signal-resolution) and 0.5b.13
(reclaim-defer-audit) take the same posture for the same reason.

SEVEN SIGNALS of THREE different strengths -- read `confidence`, never mere presence.
Two are deterministic and they demand OPPOSITE actions, which is the whole reason the
strength is a field rather than an implicit ordering:

  pq_answered      DETERMINISTIC. The defer STRUCTURALLY cites a `pq-<slug>` (the goal's
                   `blocker_ref`, or a `pq:` token in the defer text; a pq id merely
                   QUOTED in prose is not a citation, g-115-11645) and that pending
                   question now reads `answered` or `resolved`. The blocking condition
                   named by the defer has a RECORDED answer. Strongest signal, because
                   the join key was written by the defer's own author. A question filed
                   through pending-questions-add.sh is a GOAL (g-115-13149): its status
                   is read from the goal store and translated by
                   _pending_question_goal.question_status; the per-agent
                   pending-questions.yaml files hold only the questions filed before.

  pq_closed_by_agent
                   NO CONFIDENCE (`none`). The cited question reads `answered` or
                   `resolved`, but its `answered_by` names an AGENT (it OPENS with a
                   directory under agents_root, ended by a non-alphanumeric: `alpha
                   worker Body` and `alpha-on-behalf-of-user` both count). An agent
                   closing a question is not a
                   human granting the condition, so it must never reach the deterministic
                   rung; the signal stays visible so the closure can be audited. An
                   empty or unreadable answerer is NOT read as an agent: the status is
                   what a question filed before `answered_by` existed has (back-ported
                   from the ZDS fix 6afb1d256, g-115-11645).

  pq_retired       DETERMINISTIC, and the INVERSE verdict. The cited question was
                   WITHDRAWN, so the answer this defer waits on is never coming: the
                   clearing path is DEAD, not satisfied. Re-premise the defer or
                   re-file the question. Must never be read as a grant.

  board_directive  HEURISTIC, EVIDENCE-ONLY. A board post newer than the defer names
                   the goal-id in its tags or text. Says a human spoke about this goal
                   AFTER it was blocked -- NOT that they granted the condition. Never
                   act on this alone; open the post.

  pq_missing       NO CONFIDENCE (`none`). The defer cites a `pq-` id that exists in
                   no agent's file, read from a COMPLETE map. Nothing arrived; the
                   defer's own citation is broken (guard-1197: confirm a block is
                   really filed before trusting it). Ranked BELOW heuristic
                   deliberately -- collapsing it upward made the precheck renderer
                   announce a board post that was never found, which is this sweep
                   manufacturing exactly the kind of confident unsupported claim it
                   exists to catch.

  pq_evicted_or_missing
                   NO CONFIDENCE (`none`), and `pq_missing`'s twin for a defer OLDER than
                   the goal-eviction window. A closed goal leaves the goal store
                   EVICTION_WINDOW_HOURS later with no record-level recovery, so for a
                   question carried by a goal "the id is in no store" no longer means
                   "never filed": it may have been answered and gone. The sweep cannot
                   tell the two apart, so it does not claim a broken citation; the
                   answer, if there was one, is on the decisions channel. A defer
                   YOUNGER than the window keeps `pq_missing`: a question its defer
                   waits on closes after the defer was set, so it cannot have gone yet.

  pq_unverifiable  NO CONFIDENCE (`none`), and NOT a finding about the defer. The
                   cited id is absent from what was read, but the pending-question
                   map is known-INCOMPLETE (see `errors`): a file could not be read,
                   or the store listing failed, or the goal store could not be queried.
                   A negative needs a complete corpus, so this is the honest form of
                   `pq_missing` when it does not have one (g-115-4265).

A vacuous zero is the failure mode this sweep must not have (rb-245). If a source
cannot be read, the verdict is `unreadable`, never a clean 0 -- a sweep that reports
"nothing to surface" because it read nothing would hide the exact class it exists to
catch, forever. A source that fails while defers WERE examined is `partial`: records
(possibly none) plus `errors`, never `hits` or `clean`. `errors` is the second key of
the payload so no truncated read of it drops it. Always exits 0: it is a precheck
detective and must never block the loop.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import _pending_question_goal as pqg  # noqa: E402  how a question goal is recognised and read
import _rt  # noqa: E402  canonical daemon client
import _lane_routing as _lr  # noqa: E402  shared breadcrumb + cooldown (item 329)
from _dt import parse_naive_iso  # noqa: E402
from _paths import agents_root  # noqa: E402

DEFER_PREFIX = "human_blocked"
LIVE_STATUSES = ("pending", "in-progress", "blocked")
ANSWERED_STATUSES = ("answered", "resolved")
# Deliberately NOT folded into ANSWERED_STATUSES: `retired` means the question was
# WITHDRAWN, which kills the defer's clearing path rather than satisfying it. Both
# are deterministic and both are actionable, but they call for opposite actions.
RETIRED_STATUSES = ("retired",)
# Signal strength ordering. `none` is a real rung, not a filler: it is what
# `pq_missing` carries, and collapsing it into `heuristic` makes a reader (or a
# renderer) claim evidence arrived when none did.
_CONF_RANK = {"deterministic": 2, "heuristic": 1, "none": 0}

# pq ids are freeform slugs after the `pq-` stem. `.` and `-` are LEGAL INSIDE an id
# (`pq--ci-repo-secret-swap`), which is exactly why the match must be
# right-trimmed: a defer sentence ending "...(pq-fox-wsl-relay-restart)." or
# "... pq-fox-wsl-relay-restart." otherwise captures the trailing period as part of
# the id, the lookup misses, and the sweep emits a CONFIDENT `pq_missing` — a false
# guard-1197 finding asserting the human's pending question was never filed. Caught
# on this script's first live run: 3 of 8 defers reported missing; the id was real
# and one `.` wide. A negative claim produced by a parser is still a negative claim
# (verify-before-assuming.md) — the second signal was a plain grep of the pq files.
PQ_RE = re.compile(r"\bpq-[A-Za-z0-9][A-Za-z0-9_.-]*")
_PQ_TRAILING = ".-_,;:)]}"
# A defer's premise "resource" for the guard-1249 shared-premise grouping: the first
# SLUG token after the prefix. BOTH separators are accepted, and the second one is the
# load-bearing half. This was written snake_case-only, asserting that is "how these
# defers are conventionally written" — measured 2026-09-13 (zeta) that claim is
# FALSE: 0 of 19 live human_blocked defers matched, so `shared_premise_clusters` had
# been permanently `{}`, which reads exactly like the healthy answer "no shared premises
# exist". The live convention is KEBAB-case, per CLAUDE.md "lowercase, kebab-case
# (hyphens, no spaces, no underscores)" — the writers followed the house rule and the
# regex did not. Four defers declare `quiet-window` membership of  in plain
# text (, , , and the master handle itself) and the join
# could not see a single one. Blast radius enumerated BEFORE the change (guard-2499):
# widening to [_-] newly matches exactly those 4, forming one cluster, zero singletons
# and zero prose false positives — a prose defer cannot be caught by it, because its
# first two words are separated by a SPACE, which is in neither character class.
# Positive control for any future edit here: `human_blocked: dev_pool_session ...`
# must match with group(1) == "dev_pool_session".
PREMISE_RE = re.compile(r"^human_blocked:\s*([a-z0-9]+(?:[_-][a-z0-9]+){1,})")
# A `pq:` token in the defer text is a STRUCTURED citation of a pending question; a bare
# `pq-<slug>` inside a sentence is only a MENTION. The slug may be written with or
# without its `pq-` stem; _structured_pq_ids normalizes it. The lookbehind keeps a
# slug that merely ends in "pq" (`foo-pq:x`) from matching.
PQ_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])pq:\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")


class _Status(str):
    """A pending-question status that remembers WHO closed it.

    A str subclass so every comparison against a status word keeps working (the
    answered/retired sets, dict equality in the tests); `answered_by` rides along for
    the one consumer that needs it, the agent-closure check in main().
    """

    answered_by = ""

    def __new__(cls, status, answered_by=""):
        obj = super().__new__(cls, status)
        obj.answered_by = " ".join(str(answered_by or "").split())
        return obj


def _agent_roster() -> tuple[set[str], str | None]:
    """(lower-cased agent directory names, read error): who counts as an AGENT answerer.

    A failed read returns an empty set AND the error, so the agent-vs-human check is
    skipped rather than raising inside an always-exit-0 lane, and the skip is SAID
    (main() puts it on every pq_answered signal and in `roster_error`).
    """
    try:
        return {d.name.lower() for d in agents_root().iterdir() if d.is_dir()}, None
    except Exception as exc:  # noqa: BLE001
        return set(), f"roster unreadable: {exc}"


def _answered_by_agent(who: str, roster: set[str]) -> bool:
    """True when the answerer OPENS with an agent's name, ended by a non-alphanumeric
    ("alpha worker Body" and "alpha-on-behalf-of-user" yes, "owner via alpha relay" and
    "alphabet soup" no: the leading name is who spoke, the rest is routing or decoration).

    Live closers carry hyphen-decorated agent names (119 of 286 closed questions, measured
    2026-11-29, g-115-11645); a word that keeps `-` inside it never matched the roster."""
    lead = " ".join(str(who or "").lower().split())
    return any(lead.startswith(n) and (len(lead) == len(n) or not lead[len(n)].isalnum())
               for n in roster if n)


def _structured_pq_ids(goal: dict, reason: str) -> list[str]:
    """pq ids the defer cites through a STRUCTURED field, in first-seen order.

    Two forms count: the goal's `blocker_ref` (any pq id inside it), and a `pq:` token
    in the defer text. PQ_RE over the whole prose does NOT count: ZDS g-009-228 bound
    pq-pcat-seattle-onsite as its premise only because its defer text quoted that id
    while explaining this join (g-115-11645).
    """
    found = [m for m in PQ_RE.findall(str(goal.get("blocker_ref") or ""))]
    for m in PQ_TOKEN_RE.findall(reason):
        found.append(m if m.startswith("pq-") else "pq-" + m)
    ids = [p.rstrip(_PQ_TRAILING) for p in found]
    return list(dict.fromkeys(p for p in ids if len(p) > 3))


def is_live_human_blocked(goal: dict) -> bool:
    """True when `goal` is live and carries a `human_blocked` defer — this lane's population.

    A function rather than an inline filter so the 72h user digest can import the
    SAME computation for its second population leg (g-115-9894) instead of copying
    the prefix and status set, which would be a second predicate free to drift
    (guard-1802). Adopters: this script's main() and user-blocker-escalation-check.py.
    NOT a fleet-wide SSOT (guard-4622): goal-selector.py, stalled-goal-ratchet.py,
    credential-defer-recheck.py, completion_digest.py and gates/defer_classifier.py
    each still carry their own copy of the prefix.
    """
    return (goal.get("status") in LIVE_STATUSES
            and str(goal.get("defer_reason") or "").startswith(DEFER_PREFIX))


def _read_goals(source: str) -> tuple[list[dict], str | None]:
    """Return (goals, error). Never raises -- the caller renders `unreadable`."""
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:  # noqa: BLE001
        return [], f"{source} read failed: {e.body or e}"
    data = _rt.tolerant_decode_aggregate(f"[human-blocked-defer-join] {source}", out)
    if data is None:
        return [], f"{source} decode failed"
    goals = []
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            goals.append(g)
    return goals, None


def _pq_rows(doc) -> dict[str, str] | None:
    """id -> status for one parsed pending-questions document; None = unrecognised shape.

    Flatten LOCK-STEP with the reader (pending-questions-read.sh::_read_one): shape A
    `{"questions": [...]}`, shape B a list of such documents, shape C a bare list of
    entries. This reader once handled A and C only, so a shape-B file read as an agent
    with no questions.
    """
    if doc is None:
        return {}
    if isinstance(doc, dict):
        entries = doc.get("questions")
        if entries is None:
            return {}
        if not isinstance(entries, list):
            return None
    elif isinstance(doc, list):
        entries = []
        for item in doc:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("questions"), list):
                entries.extend(item["questions"])
            elif "id" in item:
                entries.append(item)
    else:
        return None
    return {str(e["id"]): _Status(str(e.get("status") or ""), e.get("answered_by"))
            for e in entries if isinstance(e, dict) and e.get("id")}


def _load_pq_copy(read, *args) -> tuple[dict[str, str] | None, str | None]:
    """(rows, problem) for ONE copy of ONE file; (None, None) means no such file.

    `read(*args)` returns the copy's bytes. `problem` is the exception type plus the
    parser position, never a snippet and never `str(error)`: these files hold
    questions addressed to the owner, and a YAML error's text quotes the offending line.
    """
    import yaml  # noqa: PLC0415
    try:
        raw = read(*args)
    except (FileNotFoundError, NotADirectoryError):
        return None, None
    except Exception as e:  # noqa: BLE001
        return None, f"read failed ({type(e).__name__})"
    try:
        doc = yaml.safe_load(raw.decode("utf-8"))
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        at = f" line {mark.line + 1} col {mark.column + 1}" if mark is not None else ""
        problem = str(getattr(e, "problem", "") or "")[:80]
        return None, f"{type(e).__name__}{at}" + (f": {problem}" if problem else "")
    except UnicodeDecodeError as e:
        return None, f"UnicodeDecodeError at byte {e.start}"
    except ValueError as e:  # a constructor refusing a value, e.g. an impossible date
        return None, type(e).__name__
    rows = _pq_rows(doc)
    if rows is None:
        return None, f"unrecognized top-level shape ({type(doc).__name__})"
    return rows, None


def _read_pending_questions() -> tuple[dict[str, str], str | None]:
    """Map pq-id -> status across EVERY agent, not just the bound one.

    The second element is None ONLY when the map is COMPLETE. Anything that could not
    be completed -- a corrupt or unreadable file, a failed store read or listing, no
    backend -- is named in it, and the caller must then read a cited id it cannot
    find as UNVERIFIABLE, never as missing (g-115-4265: a swallowed per-agent error
    and a stale peer mirror each manufactured a confident `pq_missing` for ids that
    were real and filed).

    Per agent, the STORE OF RECORD is read (`read_authoritative_bytes`; `read_text`
    serves a diverged local mirror) with the local mirror's rows beneath it, so a
    question its owner filed minutes ago and the store has not received is still
    known. The roster is the store listing plus the local agent dirs, never a glob
    over local files: a glob cannot tell an unreadable file from an agent with none,
    and sees nothing for a peer a cold box never materialised (guard-980,
    guard-2549). Residual: a row filed on another box and not yet in the store still
    reads missing for the minutes the push takes (guard-5369).
    """
    try:
        import yaml  # noqa: F401, PLC0415
    except Exception as e:  # noqa: BLE001
        return {}, f"pyyaml unavailable: {e}"
    try:
        root = agents_root()
    except Exception as e:  # noqa: BLE001  the lane must never raise (always exits 0)
        return {}, f"agents_root unavailable ({type(e).__name__})"
    failures: list[str] = []
    backend = None
    try:
        from storage_backend import get_backend  # noqa: PLC0415
        backend = get_backend()
    except Exception as e:  # noqa: BLE001
        failures.append(f"storage backend unavailable ({type(e).__name__})")
    names: set[str] = set()
    try:
        names.update(d.name for d in root.iterdir() if d.is_dir())
    except OSError as e:
        failures.append(f"agents_root unreadable ({type(e).__name__})")
    if backend is not None:
        try:
            names.update(Path(str(n).rstrip("/")).name for n in backend.list_dir(root))
        except Exception as e:  # noqa: BLE001
            failures.append(f"store listing failed ({type(e).__name__})")

    out: dict[str, str] = {}
    files = 0
    for name in sorted(names):
        path = root / name / "session" / "pending-questions.yaml"
        local, local_problem = _load_pq_copy(path.read_bytes)
        store, store_problem = ((None, None) if backend is None else
                                _load_pq_copy(backend.read_authoritative_bytes, path))
        if store_problem:
            failures.append(f"{name} store: {store_problem}")
        if local_problem and store is None:  # a bad mirror is moot beside a good store
            failures.append(f"{name} local: {local_problem}")
        for rows in (local, store):  # the store last, so it wins on a shared id
            if rows is not None:
                files += 1
                out.update(rows)
    if failures:
        more = f" (+{len(failures) - 5} more)" if len(failures) > 5 else ""
        return out, "pending-questions map INCOMPLETE — " + "; ".join(failures[:5]) + more
    if not files:
        return out, "no pending-questions.yaml found in the store or under agents_root"
    return out, None


def _read_question_goals() -> tuple[dict[str, str], str | None]:
    """Map pq-id -> status (question vocabulary) for questions carried by GOALS.

    A question filed through pending-questions-add.sh is a goal (g-115-13149), so the
    pending-questions.yaml map alone cannot know it. The error is returned, never
    swallowed, so a cited id the caller cannot find is read as UNVERIFIABLE rather
    than missing.
    """
    rows, err = pqg.fetch_question_goals()
    if err:
        return {}, err
    closers = {}
    for g in rows:
        e = pqg.entry_from_goal(g)
        if e and e["status"] == "resolved":
            closers[e["id"]] = e.get("answered_by", "")
    return {qid: _Status(st, closers.get(qid, ""))
            for qid, st in pqg.status_map(rows).items()}, None


def _now() -> datetime:
    return datetime.now()  # naive UTC (TZ=UTC), the shape parse_naive_iso returns


def _past_eviction_window(defer_set_at) -> bool:
    """True when a defer is old enough that the question it waits on could be evicted.

    A goal-backed question closes at some time >= the moment the defer was set (the defer
    waits on it) and leaves the store EVICTION_WINDOW_HOURS later, so while the defer is
    younger than the window the question cannot have gone. A defer whose timestamp cannot
    be read cannot be shown young, so it counts as old.
    """
    set_at = parse_naive_iso(defer_set_at) if defer_set_at else None
    return set_at is None or _now() - set_at >= timedelta(hours=pqg.EVICTION_WINDOW_HOURS)


def _read_board(channels: list[str], since: str) -> tuple[list[dict], str | None]:
    """Board posts across the named channels via the daemon (the canonical path)."""
    msgs: list[dict] = []
    errs: list[str] = []
    for ch in channels:
        try:
            raw = _rt.rt_call("GET", "/v1/board/read",
                              query=f"channel={ch}&since={since}&json=1")
        except _rt.RtError as e:  # noqa: BLE001
            errs.append(f"{ch}: {e.body or e}")
            continue
        for line in (raw or "").splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                msgs.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return msgs, ("; ".join(errs) if errs else None)


def _match_board(goal_id: str, defer_set_at: str | None, msgs: list[dict]) -> list[dict]:
    """Board posts NEWER than the defer that name this goal in tags or text."""
    cutoff = parse_naive_iso(defer_set_at) if defer_set_at else None
    hits = []
    for m in msgs:
        tags = [str(t) for t in (m.get("tags") or [])]
        if goal_id not in tags and goal_id not in str(m.get("text") or ""):
            continue
        if cutoff is not None:
            ts = parse_naive_iso(m.get("timestamp"))
            if ts is not None and ts <= cutoff:
                continue  # predates the defer -- cannot have satisfied it
        hits.append({
            "id": m.get("id"), "author": m.get("author"), "type": m.get("type"),
            "channel": m.get("channel"), "timestamp": m.get("timestamp"),
            "text": str(m.get("text") or "")[:180],
        })
    return hits


def _describe(r: dict, lane: str) -> str:
    names = ",".join(sorted({s["signal"] for s in r.get("signals") or []}))
    return (f"Human-blocked join (0.5b.15): [{r.get('goal_id')}] {names} "
            f"({r.get('best_confidence')}) — routing to lane {lane}. Read the cited pq "
            f"or post before acting; a mention is not a grant (guard-1249). "
            f"Detective-only: no goal was mutated. {r.get('title') or ''}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--since", default="168h",
                    help="board lookback window (default 168h)")
    ap.add_argument("--channels", default="decisions,coordination,general",
                    help="comma-separated board channels to join against")
    ap.add_argument("--output", choices=("text", "json"), default="text")
    _lr.add_arguments(ap)
    args = ap.parse_args()

    errors: list[str] = []
    goals: list[dict] = []
    for src in ("world", "agent"):
        g, err = _read_goals(src)
        if err:
            errors.append(err)
        goals.extend(g)

    deferred = [g for g in goals if is_live_human_blocked(g)]

    pq_status, pq_err = _read_pending_questions()
    if pq_err:
        errors.append(pq_err)
    # The goal leg wins on a shared id, as it does in pending-questions-read.sh.
    goal_pq, goal_pq_err = _read_question_goals()
    if goal_pq_err:
        errors.append(goal_pq_err)
    pq_status = {**pq_status, **goal_pq}
    pq_complete = pq_err is None and goal_pq_err is None  # only a COMPLETE map licenses `pq_missing`
    roster, roster_err = _agent_roster()  # who counts as an agent answerer ()
    msgs, board_err = _read_board([c.strip() for c in args.channels.split(",") if c.strip()],
                                  args.since)
    if board_err:
        errors.append(board_err)

    # guard-1249: group by shared premise resource so nobody batch-clears a cluster.
    premise_counts: dict[str, int] = {}
    for g in deferred:
        m = PREMISE_RE.match(str(g.get("defer_reason") or ""))
        if m:
            premise_counts[m.group(1)] = premise_counts.get(m.group(1), 0) + 1

    records = []
    for g in deferred:
        reason = str(g.get("defer_reason") or "")
        gid = str(g.get("id"))
        signals = []

        for pq in _structured_pq_ids(g, reason):
            st = pq_status.get(pq)
            if st is None and not pq_complete:
                signals.append({"signal": "pq_unverifiable", "confidence": "none", "pq": pq,
                                "detail": "cited pending-question not found in the "
                                          "readable files, and the pending-question map "
                                          "is INCOMPLETE (see errors) -- NOT a broken "
                                          "citation; re-run once the unreadable source "
                                          "is back"})
            elif st is None and _past_eviction_window(g.get("defer_reason_set_at")):
                signals.append({"signal": "pq_evicted_or_missing", "confidence": "none",
                                "pq": pq,
                                "detail": "cited pending-question is in no store and this "
                                          "defer is older than the goal-eviction window "
                                          f"({pqg.EVICTION_WINDOW_HOURS}h): a question "
                                          "carried by a goal is evicted after it closes, "
                                          "so it may have been answered and gone. Read the "
                                          "decisions channel for the answer before "
                                          "treating the citation as broken"})
            elif st is None:
                signals.append({"signal": "pq_missing", "confidence": "none", "pq": pq,
                                "detail": "cited pending-question not found in any "
                                          "agent's file (guard-1197: verify it is "
                                          "actually filed before trusting the block)"})
            elif st in ANSWERED_STATUSES and _answered_by_agent(
                    getattr(st, "answered_by", ""), roster):
                signals.append({"signal": "pq_closed_by_agent", "confidence": "none",
                                "pq": pq, "pq_status": str(st),
                                "answered_by": st.answered_by,
                                "detail": f"cited pending-question reads {st} but an AGENT "
                                          "closed it: that is not a human granting the "
                                          "defer's condition. Open the question and the "
                                          "board before treating the block as cleared"})
            elif st in ANSWERED_STATUSES:
                signals.append({"signal": "pq_answered", "confidence": "deterministic",
                                "pq": pq, "pq_status": str(st),
                                "detail": f"cited pending-question is now {st}"
                                          + (" -- the agent-vs-human answerer check DID NOT "
                                             f"RUN ({roster_err}); a close by an agent would "
                                             "read the same" if roster_err else "")})
            elif st in RETIRED_STATUSES:
                # A DEAD CLEARING PATH, not a satisfied condition -- the opposite
                # verdict from pq_answered, and it must never be read as one. The
                # question this defer waits on was withdrawn, so the answer it names
                # is never coming and the defer is frozen permanently. Found on the
                # first live run: 3 defers cite the fleet's ONE retired pq, and
                # because `retired` sits in neither the answered nor the missing
                # branch they produced no signal at all -- silently falling through
                # the very sweep written to catch defers with no clearing path.
                # Re-derive the premise or re-file the question; do not just clear.
                signals.append({"signal": "pq_retired", "confidence": "deterministic",
                                "pq": pq, "pq_status": st,
                                "detail": "cited pending-question was RETIRED — the "
                                          "stated clearing path no longer exists, so "
                                          "this defer can never be satisfied as "
                                          "written; re-premise it or re-file the "
                                          "question (do NOT read this as granted)"})

        hits = _match_board(gid, g.get("defer_reason_set_at"), msgs)
        if hits:
            signals.append({"signal": "board_directive", "confidence": "heuristic",
                            "posts": hits[:4], "post_count": len(hits),
                            "detail": "board post(s) newer than the defer name this "
                                      "goal -- evidence a human spoke about it, NOT "
                                      "proof the condition was granted; open the post"})

        if not signals:
            continue

        pm = PREMISE_RE.match(reason)
        premise = pm.group(1) if pm else None
        rec = {
            "goal_id": gid, "source": g.get("_source"),
            "aspiration_id": g.get("_aspiration_id"),
            "status": g.get("status"), "intended_agent": g.get("intended_agent"),
            "claimed_by": g.get("claimed_by"),
            "title": str(g.get("title") or "")[:110],
            "defer_reason": reason[:240],
            "defer_reason_set_at": g.get("defer_reason_set_at"),
            "premise_resource": premise,
            "shared_premise_count": premise_counts.get(premise, 1) if premise else 1,
            "signals": signals,
        }
        # Rank by the STRONGEST signal actually present. The earlier form was a
        # deterministic/heuristic binary, which mislabelled the one case that has
        # NEITHER: a record whose only signal is `pq_missing` (confidence "none")
        # had nothing arrive at all -- its defer merely cites a question that does
        # not exist. Calling that "heuristic" made the precheck renderer announce
        # a board post that was never found, i.e. this sweep manufacturing a
        # confident claim about evidence it never saw -- the exact failure class
        # the sweep exists to catch, turned on itself. Caught by the mandated
        # re-read of the phase pseudocode (pre-completion-review rule 1).
        rec["best_confidence"] = max((s["confidence"] for s in signals),
                                     key=lambda c: _CONF_RANK.get(c, 0))
        records.append(rec)

    records.sort(key=lambda r: (-_CONF_RANK.get(r["best_confidence"], 0), r["goal_id"]))

    # A read failure must never render as a clean zero (rb-245), and must not hide
    # behind `hits` either: with defers examined and a source failed, the verdict is
    # `partial` and `errors` rides directly after it ().
    verdict = ("unreadable" if errors and not deferred
               else "partial" if errors
               else "hits" if records else "clean")
    result = {
        "verdict": verdict,
        "errors": errors,
        "scanned": len(goals),
        "human_blocked_defers": len(deferred),
        "records": records,
        "deterministic_count": sum(1 for r in records
                                   if r["best_confidence"] == "deterministic"),
        "close_artifact_count": sum(1 for r in records for s in r["signals"]
                                    if s["signal"] == "pq_closed_by_agent"),
        "roster_error": roster_err,
        "shared_premise_clusters": {k: v for k, v in premise_counts.items() if v > 1},
        "mutates": False,
    }
    if args.post_routing:
        # A breadcrumb to the owner's lane for each record, never a clear: the
        # join proves a message MENTIONS a goal, not that it GRANTS the condition.
        result.update(_lr.route_hits(
            records, lane="human-blocked", owner_of=_lr.owner_of_goal,
            describe=_describe, cooldown_hours=args.cooldown_hours, post=True,
            board_log_path=args.board_routing_log, no_board=args.no_board,
            who="human-blocked-defer-join"))

    if args.output == "json":
        print(json.dumps(result, indent=2))
        return 0

    if errors:
        print(f"[human-blocked-defer-join] WARN unreadable source(s): {'; '.join(errors)}",
              file=sys.stderr)
    print(f"[human-blocked-defer-join] {len(deferred)} human_blocked defer(s) of "
          f"{len(goals)} goals examined; {len(records)} with an arriving signal "
          f"({result['deterministic_count']} deterministic) verdict={verdict}")
    if args.post_routing:
        print(f"    {_lr.summary(result)}")
    for k, v in result["shared_premise_clusters"].items():
        print(f"    NOTE {v} defers share premise '{k}' — guard-1249: probe each "
              f"premise separately, never batch-clear the cluster")
    for r in records:
        print(f"  {r['goal_id']:<12} {r['source']:<6} [{r['best_confidence']}] {r['title']}")
        print(f"      defer: {r['defer_reason'][:100]}")
        for s in r["signals"]:
            print(f"      - {s['signal']} ({s['confidence']}): {s['detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
