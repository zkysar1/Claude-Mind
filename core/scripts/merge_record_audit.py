#!/usr/bin/env python3
"""merge_record_audit — diff governed stores BY RECORD ID against a pre-merge state.

guard-424 mandates this audit after any raw `git merge` that touches a store with a
handler in ``coordination_merge.py``; it had been hand-rolled four times
(2026-08-04, 09-06, 09-10, 09-14) before gap-042 forged it.

THREE GUARDRAILS SHAPE EVERY DESIGN DECISION HERE. They are not decoration — each
one names a way this audit produces a confident wrong answer:

  guard-424  A raw merge resolves aspirations.jsonl LINE BY LINE, and that file is
             ONE LINE PER ASPIRATION with goals nested inside. Taking origin's side
             of a single line silently reverts EVERY goal on it — statuses,
             completion metadata, defer_reasons — with no conflict marker. So the
             audit must compare per-id STATUS and per-id PRESENCE of
             completed_date / completed_by / defer_reason, not just id sets.
  guard-598  Compare unique-ROW SETS, never line counts. A correct deduplicating
             merge is indistinguishable from data loss by count, and the alarm it
             raises is loud, plausible and wrong (measured: a clean merge took
             changelog.jsonl BELOW BOTH PARENTS). A result EXCEEDING the pre-state
             is expected — those are this session's own newer writes.
  guard-1017 Parse the JSON and match the id FIELD. `grep -c` counts LINES
             CONTAINING a match; ids appear as REFERENCES inside other records'
             prose, so it answers wrongly in the reassuring direction. A grep count
             once authorized a `git restore` that destroyed 15 goal records.

EXIT CODES — non-zero means GENUINE LOSS, so this is safe to wire into a post-merge
path (which is the real prize: it turns a rule someone must remember into a step
that always runs):
    0  clean, or only gains/re-serializations
    1  GENUINE LOSS — records or terminal fields absent from the post-state
    2  usage / the pre-state could not be resolved at all

FOUR DESIGNED MERGE OUTCOMES THE AUDIT MISREAD (g-115-11235): three are NOT LOSS and one
is NOT CLEAN. Each exculpatory class is COUNTED in the store's result, never silently dropped:
    RENUMBER  a goal the merge re-id'd (the loser of an id collision) is judged where
              it now lives, not against the other side's goal at its old id
    EVICTED   a goal tombstoned in archived_census.evicted_ids is not unreachable
    RELEASE   a terminal field that vanished because the OTHER side cleared it on purpose:
              our side still equals the merge base and the post-state equals the second parent
    FORK      a GAINED record whose displaced_from holder shares its `created` is the
              stale half of a rule fork: the store's verdict is LOSS, not a clean gain
The fork list is computed apart and decides the verdict alone, so no exculpation above can
silence it.

THE GIT DRIVER'S THREE LEDGERS (g-115-11566). The audit read exactly coordination_merge._HANDLERS, and
the git driver dispatches experience.jsonl, experience-archive.jsonl and journal.jsonl ITSELF, ahead of
that registry (git-merge-ayoai-ledger._JSONL_ID_UNION). Those stores were never audited: a merge that
put an old copy of an edited experience record back reported loss 0. They are audited now, the set read
from the driver (_load_driver_dispatch), by the driver's own three-way rule, which needs the merge's
inputs (_merge_inputs). Without a two-parent merge every absent record is reported.
    LOSS          a pre-state record the post-state lacks that nothing explains: it is not in the
                  companion archive and the other side did not delete it
    PEER-DELETED  that last case, counted and not LOSS: the driver applies a delete the other side made
    REGRESSION    reverted_edit: a side changed a record and the post-state holds the base's copy, so
                  the edit did not arrive. A retrieval_stats difference alone is no edit: the driver
                  merges that counter per field
carrier_merge_audit.py is the sibling for the PREVIEW of a carrier merge (three blobs and a merge-tree
result, which a commit-pair audit cannot take). The two stay separate scripts on purpose.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

RC_OK = 0
RC_LOSS = 1
RC_USAGE = 2
# A CRASH MUST NOT LOOK LIKE LOSS (fresh-eyes F1). An uncaught exception exits 1 in
# CPython, which is exactly RC_LOSS — so a registry import failure, a missing git, or
# an undecodable store would report "GENUINE LOSS" to anything reading the exit code.
# For a script whose whole purpose is to gate a post-merge path that is the fail-CLOSED
# direction the wiring goal () explicitly must not have: iteration-push.sh's
# own comments say a wrongly-refusing gate there "silently freezes framework sync for
# the box". Internal faults get their OWN code, and main() catches everything.
RC_INTERNAL = 4

SCRIPTS = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS.parent.parent

# Terminal statuses. A move OUT of this set is a backward lifecycle move — the
# exact damage guard-424 measured (completed -> pending with completed_date and
# completed_by stripped, on records that had genuinely closed the day before).
# "superseded" and "decomposed" close a goal too (aspirations.py
# TERMINAL_GOAL_STATUSES): pruning drops them with the rest, and without them
# here a pruned superseded goal read as LOSS (measured downstream 2026-10-22).
TERMINAL = {"completed", "skipped", "expired", "superseded", "decomposed",
            "retired", "archived", "resolved"}

# The fields whose DISAPPEARANCE is loss even when the record survives. guard-424
# names these three explicitly; they are the ones a line-wise merge drops silently.
TERMINAL_FIELDS = ("completed_date", "completed_by", "defer_reason")

# THE LIFECYCLE FIELD IS NOT ALWAYS `status` (fresh-eyes F2). pipeline records key
# on `stage` and carry NO `status` at all, so a hardcoded `.get("status")` made the
# backward-lifecycle check silently INERT on the pipeline store — a store guard-424
# names explicitly, and the one the 2026-09-14 encounter was about. Measured: an
# archived -> active pipeline revert returned [] while a completed -> pending goal
# revert returned ["backward_lifecycle"], same function, same call.
LIFECYCLE_FIELDS = ("status", "stage")


def _lifecycle(rec: dict) -> "tuple[str | None, str | None]":
    """(field_name, value) for whichever lifecycle field this record carries."""
    for f in LIFECYCLE_FIELDS:
        if f in rec:
            return f, rec.get(f)
    return None, None


def _load_handlers() -> dict:
    """Import the live handler registry rather than hardcoding a store list.

    Hardcoding is the drift this audit exists to catch: a store gains a handler,
    nobody updates the audit's list, and the one store most likely to need
    checking is the one silently skipped. `_HANDLERS` is the same dict the
    own-cloud sync path routes through, so the audit's scope tracks the merge
    layer's scope by construction.
    """
    spec = importlib.util.spec_from_file_location(
        "_cm_for_audit", SCRIPTS / "coordination_merge.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return dict(getattr(mod, "_HANDLERS"))


def _git(*args, cwd=None):
    return subprocess.run(["git", *args], capture_output=True, text=True,
                          cwd=str(cwd or PROJECT_ROOT))


def _tracked_paths_for(basenames: set) -> "dict[str, list[str]]":
    """Map each handler basename to every TRACKED repo path carrying it.

    A basename can legitimately appear more than once (world and meta both hold a
    changelog.jsonl), and auditing only the first would silently drop the other.
    """
    res = _git("ls-files")
    out: "dict[str, list[str]]" = {}
    if res.returncode != 0:
        return out
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        base = line.rsplit("/", 1)[-1]
        if base in basenames:
            out.setdefault(base, []).append(line)
    return out


def _read_rev(sha: str, path: str) -> "tuple[str | None, str]":
    """Return (text, verdict). verdict == 'absent' means the path did not exist at
    the pre-state — which is SKIPPED, never total loss. Conflating the two would
    make every newly-added store report as catastrophic on its first audit."""
    res = _git("show", f"{sha}:{path}")
    if res.returncode != 0:
        return None, "absent"
    return res.stdout, "ok"


def _jsonl_records(text: str) -> "tuple[list, int]":
    """Parse JSONL leniently — an unparseable line is reported, never silently
    counted as zero (a try/except that swallows a shape mismatch converts a
    measurement failure into a confident zero)."""
    recs, bad = [], 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            recs.append(json.loads(line))
        except Exception:
            bad += 1
    return recs, bad


def _canon_row(line: str) -> str:
    """Content-identity for one JSONL row: parsed and re-emitted with sorted keys
    and no incidental whitespace. An unparseable row falls back to its raw text,
    which is the conservative direction (it can only over-report, never hide)."""
    line = line.strip()
    try:
        return json.dumps(json.loads(line), sort_keys=True, separators=(",", ":"))
    except Exception:
        return line


def _goal_index(records: list) -> dict:
    """aspirations.jsonl is ONE LINE PER ASPIRATION with goals nested (guard-1017).
    The unit that gets silently reverted is the GOAL, so index goals, not lines."""
    idx = {}
    for asp in records:
        if not isinstance(asp, dict):
            continue
        for g in (asp.get("goals") or []):
            if isinstance(g, dict) and g.get("id"):
                idx[g["id"]] = g
    return idx


def _id_index(records: list) -> dict:
    return {r["id"]: r for r in records
            if isinstance(r, dict) and isinstance(r.get("id"), str)}


# A record that left a LIVE store for its companion ARCHIVE store has moved, not
# vanished. Measured on this script's own first run: 24 of 24 "lost" pipeline ids
# were sitting in pipeline-archive.jsonl. An audit that calls an archive sweep
# "loss" fires on every correct sweep, which is the guard-598 shape moved from
# counts to namespaces — a true alarm nobody can act on is a false alarm.
ARCHIVE_COMPANION = {
    "aspirations.jsonl": "aspirations-archive.jsonl",
    "pipeline.jsonl": "pipeline-archive.jsonl",
    "guardrails.jsonl": "guardrails-archive.jsonl",
    "reasoning-bank.jsonl": "reasoning-bank-archive.jsonl",
    "pattern-signatures.jsonl": "pattern-signatures-archive.jsonl",
    "experience.jsonl": "experience-archive.jsonl",
}


def _companion_ids(path: str, extractor, post_sha: "str | None" = None) -> "tuple[set, set]":
    """Ids reachable in the companion archive, plus displaced_from aliases there.

    `displaced_from` is the merge handler's own record that it RENUMBERED a
    colliding id. A renumbered record is present under a new id, so treating its
    old id as lost reports the collision-resolution mechanism as data loss.
    """
    base = path.rsplit("/", 1)[-1]
    comp = ARCHIVE_COMPANION.get(base)
    if not comp:
        return set(), set()
    crel = f"{path.rsplit('/', 1)[0]}/{comp}"
    if post_sha:
        text, v = _read_rev(post_sha, crel)
        if v == "absent":
            return set(), set()
    else:
        cpath = PROJECT_ROOT / crel
        if not cpath.exists():
            return set(), set()
        text = cpath.read_text(encoding="utf-8", errors="replace")
    recs, _ = _jsonl_records(text)
    idx = extractor(recs)
    return set(idx), _displaced_aliases(idx) | _superseded_ids(idx)


def _superseded_ids(idx: dict) -> set:
    """Ids that a LIVE record names as its predecessor via `origin_signal`.

    A goal can be retired by being SUCCEEDED: the successor carries
    `origin_signal: "<prefix>:<old-id>"` (e.g. `residual:g-014-84`,
    `unblock:g-115-2888`) and the original is removed. That is a designed
    transition, and an audit blind to it reports the succession as data loss.

    Measured 2026-09-15, and it is the reason this filter exists: after six other
    filters the audit's ONE surviving finding was `g-014-84` — HIGH, pending,
    absent from all four aspiration stores. It looked real enough that an Unblock
    goal was drafted to restore it. The goal-duplication gate refused the filing
    and named `g-014-97` ('Re-measure the CISA poll cadence …',
    `origin_signal: residual:g-014-84`, created 2026-09-13, live and pending).
    The obligation had been carried forward two days earlier; nothing was lost.
    The gate caught what six filters and a deliberate investigation did not.

    MATCHED ON THE STRUCTURED FIELD ONLY, never on prose. guard-1017: ids appear
    as references inside descriptions and outcome_notes, so a substring scan over
    record text would mark almost anything as superseded. `origin_signal` is a
    controlled `<prefix>:<tag>` field, so an exact suffix match is narrow.
    """
    out = set()
    for rec in idx.values():
        if not isinstance(rec, dict):
            continue
        sig = rec.get("origin_signal")
        if isinstance(sig, str) and ":" in sig:
            tail = sig.rsplit(":", 1)[-1].strip()
            if tail:
                out.add(tail)
    return out


def _displaced_aliases(idx: dict) -> set:
    out = set()
    for rec in idx.values():
        df = rec.get("displaced_from") if isinstance(rec, dict) else None
        for d in ([df] if isinstance(df, str) else (df or [])):
            if isinstance(d, str):
                out.add(d)
    return out


def _displaced_from_ids(rec) -> list:
    """The ids a record names in `displaced_from` (a string, or a list on some stores)."""
    df = rec.get("displaced_from") if isinstance(rec, dict) else None
    if isinstance(df, str):
        return [df]
    return [d for d in df if isinstance(d, str)] if isinstance(df, (list, tuple)) else []


def _goal_relation(pre: dict, post: dict) -> str:
    """'same', 'different' or 'unknown': is `post` the same LOGICAL goal as `pre`?

    The merge layer's own identity (coordination_merge._goal_identity): `alloc_nonce`
    when both carry one — immutable and unique, so two nonces that differ are two
    goals — else (created_at, title). A goal carrying neither is 'unknown', and the
    caller falls back to comparing by id, which is what this audit did before.
    """
    na, nb = pre.get("alloc_nonce"), post.get("alloc_nonce")
    if na and nb:
        return "same" if na == nb else "different"
    ka = (pre.get("created_at"), pre.get("title"))
    kb = (post.get("created_at"), post.get("title"))
    if all(ka) and all(kb):
        return "same" if ka == kb else "different"
    return "unknown"


def _renumber_map(pre_idx: dict, post_idx: dict) -> dict:
    """{pre id: (successor id, how)} for goals the merge RENUMBERED (goal stores only).

    A collision between two goals re-ids the loser and leaves the OTHER side's goal at
    the contested id, so judging pre[id] against post[id] compares two different goals.
    Measured on downstream merge 9976a960f: g-001-1033 and g-001-1034 read as completed ->
    pending, verdict LOSS, when both had been renumbered (displaced_from the old ids)
    and were still completed. A goal counts as renumbered when the post-state holds a
    DIFFERENT goal at its old id (or none) and the SAME goal at another id.

    The match is on `alloc_nonce` when the pre goal carries one, because displaced_from
    is written ONCE, at the first re-id, and names the first hop: a goal that moved
    twice cannot be found by it. Measured in an alpha carrier drain, 2026-10-28: nonce
    a30ada989929, displaced_from g-001-439, id g-001-443 on HEAD and g-001-445 in the
    merge-tree result. A goal without a nonce (12 percent of the store, measured
    2026-08-31) is matched on the merge layer's fallback identity (created_at, title)
    PLUS a displaced_from naming the old id: displaced_from alone is not evidence of
    the same goal (guard-1896). An ambiguous match says nothing, which keeps the
    id comparison and so errs toward reporting.
    """
    by_nonce, by_key = {}, {}
    for gid, g in post_idx.items():
        if g.get("alloc_nonce"):
            by_nonce.setdefault(g["alloc_nonce"], []).append(gid)
        if g.get("created_at") and g.get("title"):
            by_key.setdefault((g["created_at"], g["title"]), []).append(gid)
    out = {}
    for rid, pre in pre_idx.items():
        here = post_idx.get(rid)
        if here is not None and _goal_relation(pre, here) != "different":
            continue  # still at its id, or nothing says otherwise: the id comparison stands
        n = pre.get("alloc_nonce")
        by_n = [c for c in by_nonce.get(n, []) if c != rid] if n else []
        if len(by_n) == 1:
            out[rid] = (by_n[0], "alloc_nonce")
            continue
        key = (pre.get("created_at"), pre.get("title"))
        if by_n or not all(key):
            continue
        legacy = [c for c in by_key.get(key, [])
                  if c != rid and rid in _displaced_from_ids(post_idx[c])]
        if len(legacy) == 1:
            out[rid] = (legacy[0], "displaced_from")
    return out


def _evicted_ids(records: list) -> set:
    """Goal ids the merge layer holds TOMBSTONED: every aspiration's archived_census.evicted_ids.

    Eviction removes a finished goal from the live list and records only its id here,
    with NO copy in the companion archive, so the archive filter cannot see it.
    Measured downstream, 2026-09-17: integrating 1230 origin commits into a two-week-stale
    clone, the audit flagged 28 non-terminal goals as lost and exited 1; all 28 were
    evicted with terminal dispositions (24 completed, 3 skipped, 1 expired), because
    terminality is tested at the PRE state and a stale box reads every goal finished
    in the gap as open. Read the way coordination_merge._merge_aspiration_record
    reads it ({status: [ids]}, garbage-tolerant), so "evicted" means what the merge
    layer means by it.
    """
    out = set()
    for asp in records:
        census = asp.get("archived_census") if isinstance(asp, dict) else None
        ids = census.get("evicted_ids") if isinstance(census, dict) else None
        for vals in (ids.values() if isinstance(ids, dict) else ()):
            if isinstance(vals, list):
                out.update(str(gid) for gid in vals)
    return out


def _forks(pre_idx: dict, post_idx: dict) -> list:
    """GAINED records that are one half of a rule FORK (id-keyed stores, not goals).

    merge_guardrails keys a record on (created, full rule), so a rule edit on one side
    yields two records with the SAME `created`: the edited one and the stale copy,
    re-id'd with displaced_from naming the contested id. Counted as a gain, the stale
    copy (it can carry a retracted claim) read CLEAN: downstream merge 9976a960f rated
    guardrails.jsonl CLEAN with guard-2182 among 10 gains. A collision between two
    UNRELATED records is also re-id'd with displaced_from, but they were created at
    different moments, so a shared `created` is what separates a fork from a collision.
    """
    out = []
    for rid in sorted(set(post_idx) - set(pre_idx)):
        rec = post_idx[rid]
        created = rec.get("created")
        if not created:
            continue
        for old in _displaced_from_ids(rec):
            holder = post_idx.get(old)
            if holder is not None and holder is not rec and holder.get("created") == created:
                out.append({"id": rid, "kind": "fork", "of": old, "created": str(created)[:40]})
                break
    return out


def _classify_absent(pre_idx: dict, absent_ids: list) -> "tuple[list, list]":
    """Split absent ids into EXPECTED (terminal at the pre-state) and ALARM.

    THIS IS THE SPLIT THAT MAKES THE EXIT CODE USABLE, and it was missing from
    the first draft. Measured on the replay that produced it: 72 goal ids present
    at the pre-state were absent from every live and archive store — which reads
    as catastrophic. Broken down by their status AT THE PRE-STATE: 64 completed,
    6 skipped, 1 expired, 1 pending. Seventy-one had reached a terminal state and
    left through the designed archival/pruning path; exactly ONE had not, and that
    one was a real HIGH-priority goal that had genuinely vanished.
    An aggregate that collapses to one item when split by a second field was never
    a measurement of loss — it was a measurement of archival, wearing loss's face.
    """
    expected, alarm = [], []
    for rid in absent_ids:
        rec = pre_idx.get(rid) or {}
        _, st = _lifecycle(rec)
        (expected if st in TERMINAL else alarm).append(
            {"id": rid, "status_at_pre": st,
             "title": str(rec.get("title") or "")[:90],
             "priority": rec.get("priority")})
    return expected, alarm


def _regressions(pre_idx: dict, post_idx: dict, renumbered: "dict | None" = None) -> list:
    """Per-id damage that leaves the record PRESENT — the half an id-set diff
    cannot see, and the half guard-424 actually measured.

    `renumbered` ({pre id: (successor id, how)}, from _renumber_map) moves the
    comparison of a renumbered goal to where it now lives: judged against whatever
    holds its OLD id it compared two different goals, and read a renumber as damage.
    """
    renumbered = renumbered or {}
    out = []
    for rid, pre in pre_idx.items():
        moved = renumbered.get(rid)
        post = post_idx.get(moved[0] if moved else rid)
        if post is None:
            continue  # counted as a lost id, not as a regression
        where = {"renumbered_to": moved[0]} if moved else {}
        pre_field, pre_st = _lifecycle(pre)
        _, post_st = _lifecycle(post)
        if pre_st in TERMINAL and post_st not in TERMINAL:
            out.append({"id": rid, "kind": "backward_lifecycle",
                        "field": pre_field, "from": pre_st, "to": post_st, **where})
        # A record that has CLOSED since the pre-state is expected to have shed
        # its defer_reason — closing clears the defer. Measured: 
        # reported a lost `human_blocked:` defer and was completed 2026-09-15,
        # same title and same created_at, i.e. the same record closing normally.
        # Without this the audit flags every goal that closed after the merge.
        if post_st in TERMINAL and pre_st not in TERMINAL:
            continue
        for f in TERMINAL_FIELDS:
            if pre.get(f) not in (None, "") and post.get(f) in (None, ""):
                # A CLEARED defer is not a DROPPED defer, and the framework
                # already draws that line: probe-before-defer rule 4 re-probes
                # `precondition_unmet:` defers every iteration and clears them on
                # success, while `human_blocked:` is documented as the one
                # structured prefix that NEVER auto-clears. So a vanished
                # precondition defer is the designed path and a vanished
                # human_blocked defer is the guard-424 damage. Measured on the
                # replay that produced this rule: 8 dropped defer_reasons, 7 of
                # them `precondition_unmet:`, 1 `human_blocked:`. Flagging all 8
                # buries the one that matters under seven that do not.
                if f == "defer_reason" and str(pre.get(f)).startswith("precondition_unmet:"):
                    continue
                out.append({"id": rid, "kind": "dropped_field", "field": f,
                            "was": str(pre.get(f))[:80], **where})
    return out


def _merge_inputs(pre_sha: str, post_sha: "str | None") -> "tuple[str | None, str | None]":
    """(base, theirs) of the merge that produced the post-state, or (None, None).

    `theirs` is the OTHER parent: MERGE_HEAD while a merge is still in progress and the
    post-state is the working tree, else the parent of the post commit (HEAD when the
    post-state is the working tree) that is not the pre-state. The pre-state must be one
    of exactly two parents, else there is no merge to read and no release can be claimed:
    a plain commit, an octopus merge and an unrelated pre-state all land here. `base` is
    the merge base of the pre-state and theirs.
    """
    theirs = None
    if not post_sha:
        mh = _git("rev-parse", "-q", "--verify", "MERGE_HEAD")
        if mh.returncode == 0 and mh.stdout.strip():
            theirs = mh.stdout.strip()
    if theirs is None:
        res = _git("rev-list", "--parents", "-n", "1", post_sha or "HEAD")
        parts = res.stdout.split() if res.returncode == 0 else []
        others = [p for p in parts[1:] if p != pre_sha]
        if pre_sha not in parts[1:] or len(others) != 1:
            return None, None
        theirs = others[0]
    base = _git("merge-base", pre_sha, theirs)
    if base.returncode != 0 or not base.stdout.strip():
        return None, None
    return base.stdout.strip(), theirs


def _side_index(sha: str, path: str, extractor) -> "dict | None":
    """The id index of `path` at `sha`, or None when the file did not exist there."""
    text, verdict = _read_rev(sha, path)
    if verdict == "absent":
        return None
    recs, _ = _jsonl_records(text)
    return extractor(recs)


def _split_released(regs: list, pre_idx: dict, base_idx, theirs_idx) -> "tuple[list, list]":
    """Split the regressions into (damage, RELEASED): a vanished terminal field the other side cleared.

    The rule is structural and keeps no list of defer prefixes: the field is gone from the
    post-state, our side (pre) still holds what the merge base held, and the second parent
    (theirs) holds nothing there, so the merge took the other side's deliberate edit. A
    prefix rule cannot see it: `human_blocked:` never auto-clears, yet a human answer
    clears it on purpose. Measured downstream: merge dc18f1d81 (a dependency's defer cleared
    two minutes after the dependency completed) and merge 530e322a1 (four human_blocked
    defers released by the owner's recorded answer) each exited 1 on goals that had been
    released legitimately, and the printed remedy would have re-blocked them. Only a
    vanished field is eligible: a backward lifecycle move is never released here, and a
    renumbered goal stays reported because its record on the other side sits under
    another id.
    """
    if base_idx is None or theirs_idx is None:
        return regs, []
    kept, released = [], []
    for g in regs:
        pre = pre_idx.get(g["id"]) or {}
        base, theirs = base_idx.get(g["id"]), theirs_idx.get(g["id"])
        f = g.get("field")
        if (g["kind"] == "dropped_field" and "renumbered_to" not in g
                and base is not None and theirs is not None
                and base.get(f) == pre.get(f) and theirs.get(f) in (None, "")):
            released.append(g)
        else:
            kept.append(g)
    return kept, released


# The three ledgers the git merge driver dispatches ITSELF, ahead of the registry. The driver's
# function name is what _main passes as the handler, so audit_store can tell them apart.
DRIVER_HANDLER = "_three_way_id_merge"

# A counter every reader bumps and the driver merges per field: a difference confined to it is
# never an edit (carrier_merge_audit.COUNTER_KEYS).
DRIVER_COUNTER_KEYS = frozenset({"retrieval_stats"})


def _load_driver_dispatch() -> dict:
    """{basename: handler} for the ledgers the git merge driver dispatches itself.

    merge_bytes checks _JSONL_ID_UNION before it asks the registry, so these basenames are
    absent from the dict _load_handlers reads. The set is read from the driver, not listed
    here, for the reason _load_handlers gives: a basename added there must not be silently
    skipped here (rb-5827)."""
    spec = importlib.util.spec_from_file_location(
        "_git_merge_ledger_for_audit", SCRIPTS / "git-merge-ayoai-ledger.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return {bn: mod._three_way_id_merge for bn in mod._JSONL_ID_UNION}


def _canon_value(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _driver_index(records: list) -> dict:
    """Records keyed by the driver's identity (key_fields=("id",)): the id when the record
    carries one, else the whole record, so journal rows, which carry none, are keyed by content."""
    out = {}
    for rec in records:
        if isinstance(rec, dict) and "id" in rec:
            out[("id", _canon_value(rec["id"]))] = rec
        else:
            out[("_canon", _canon_value(rec))] = rec
    return out


def _edit_form(rec) -> str:
    """A record's canonical form without its counters: what an EDIT of it changes."""
    if isinstance(rec, dict):
        rec = {k: v for k, v in rec.items() if k not in DRIVER_COUNTER_KEYS}
    return _canon_value(rec)


def _audit_driver_store(sha: str, path: str, handler_name: str, post_sha: "str | None",
                        pre_text: str, post_text: str) -> dict:
    """Audit one ledger the git driver merges three-way (experience, experience-archive, journal).

    The driver's rule (_three_way_id_merge): a record on both sides is kept and a one-sided EDIT
    beats the base's copy; a record on one side only is an ADD or, when the base holds it, a DELETE
    the other side made, which the merge applies. So a pre-state record the post-state lacks is loss
    only when the other side did not delete it, and a record a side changed has lost its change when
    the post-state holds the base's copy. Both need the merge's own inputs; with no two-parent merge
    to read them from, every absent record is reported and no revert can be seen. These records carry
    no lifecycle field, so the registered stores' terminal-status filters do not apply. The merge
    result is never short-circuited when it equals the pre-state: that is exactly the shape of a
    merge that dropped the other side's edit."""
    pre_recs, pre_bad = _jsonl_records(pre_text)
    post_recs, post_bad = _jsonl_records(post_text)
    pre_idx, post_idx = _driver_index(pre_recs), _driver_index(post_recs)
    archived, _ = _companion_ids(path, _id_index, post_sha)
    base_idx = theirs_idx = None
    base_sha, theirs_sha = _merge_inputs(sha, post_sha)
    if theirs_sha:
        base_idx = _side_index(base_sha, path, _driver_index) or {}
        theirs_idx = _side_index(theirs_sha, path, _driver_index) or {}

    lost = [k for k, rec in pre_idx.items() if k not in post_idx
            and not (k[0] == "id" and str(rec["id"]) in archived)]
    peer_deleted = [k for k in lost
                    if base_idx is not None and k in base_idx and k not in theirs_idx]
    deleted = set(peer_deleted)
    alarm = [k for k in lost if k not in deleted]

    reverted = []
    for k, ours in (pre_idx.items() if base_idx is not None else ()):
        if k[0] != "id" or k not in base_idx or k not in theirs_idx:
            continue
        base, theirs = base_idx[k], theirs_idx[k]
        cb, co, ct = _edit_form(base), _edit_form(ours), _edit_form(theirs)
        if co == cb and ct == cb:    # nobody changed it: the base's copy is the right answer
            continue
        held = post_idx.get(k)
        if held is not None and _edit_form(held) == cb:    # a side changed it and the base's copy is back
            edited = ours if co != cb else theirs
            reverted.append({"id": ours.get("id"), "kind": "reverted_edit",
                             "edited_by": ("both" if co != cb and ct != cb
                                           else "ours" if co != cb else "theirs"),
                             "fields": sorted(f for f in set(base) | set(edited)
                                              if f not in DRIVER_COUNTER_KEYS
                                              and base.get(f) != edited.get(f))[:6]})

    def _label(k):
        return pre_idx[k]["id"] if k[0] == "id" else "row:" + k[1][:60]

    def _title(k):
        rec = pre_idx[k]
        text = (rec.get("title") or rec.get("summary")) if isinstance(rec, dict) else None
        return str(text or _canon_value(rec))[:90]

    return {"path": path, "handler": handler_name,
            "verdict": "LOSS" if (alarm or reverted) else "CLEAN",
            "mode": ("three-way-by-record" if base_idx is not None
                     else "pre-state only (no two-parent merge to read the inputs from)"),
            "pre": len(pre_idx), "post": len(post_idx), "archived": len(archived),
            "absent_total": len(lost),
            "alarm_ids": [{"id": _label(k), "title": _title(k)} for k in alarm[:20]],
            "alarm_count": len(alarm),
            "peer_deleted": [{"id": _label(k)} for k in peer_deleted[:20]],
            "peer_deleted_count": len(peer_deleted),
            "gained_count": len(set(post_idx) - set(pre_idx)),
            "regressions": reverted[:20], "regression_count": len(reverted),
            "unparseable_lines": {"pre": pre_bad, "post": post_bad}}


def audit_store(sha: str, path: str, handler_name: str,
                post_sha: "str | None" = None) -> dict:
    pre_text, verdict = _read_rev(sha, path)
    if verdict == "absent":
        return {"path": path, "handler": handler_name, "verdict": "SKIPPED",
                "reason": f"path absent at {sha[:12]} — a store that did not exist "
                          "in the pre-state cannot have lost anything"}
    if post_sha:
        post_text, pverdict = _read_rev(post_sha, path)
        if pverdict == "absent":
            return {"path": path, "handler": handler_name, "verdict": "LOSS",
                    "reason": f"present at {sha[:12]} and ABSENT at {post_sha[:12]} "
                              "— whole-file loss"}
    else:
        live = PROJECT_ROOT / path
        if not live.exists():
            return {"path": path, "handler": handler_name, "verdict": "LOSS",
                    "reason": "present in the pre-state and ABSENT now — whole-file loss"}
        post_text = live.read_text(encoding="utf-8", errors="replace")

    if not path.endswith(".jsonl"):
        return {"path": path, "handler": handler_name, "verdict": "NOT-AUDITED",
                "reason": "keyed-YAML stores are not diffed by id by this audit; "
                          "its absence from the verdict is ignorance, not a pass"}

    if handler_name == DRIVER_HANDLER:
        return _audit_driver_store(sha, path, handler_name, post_sha, pre_text, post_text)

    pre_recs, pre_bad = _jsonl_records(pre_text)
    post_recs, post_bad = _jsonl_records(post_text)

    # APPEND-ONLY stores carry no stable id contract, so compare unique ROW SETS
    # (guard-598). (pre | post) - post == pre - post: rows present before and gone
    # after. Rows ABOVE the pre-state are this session's own writes and are fine.
    if handler_name == "merge_append_only_jsonl":
        # CANONICALIZE BEFORE COMPARING. guard-598 says compare row SETS rather
        # than line counts — but a raw-byte row set is still comparing
        # REPRESENTATION, not content, so a re-serialization (key reorder,
        # separator change) reports every rewritten row as lost. Measured on this
        # script's own first run: meta-log.jsonl reported 26 lost rows; canonical
        # re-serialization put the figure at ZERO. Same defect class as the
        # guardrail's own incident (bytes fell while record count rose), one level
        # further in — which is why the guardrail alone was not enough to avoid it.
        pre_rows = {_canon_row(l) for l in pre_text.splitlines() if l.strip()}
        post_rows = {_canon_row(l) for l in post_text.splitlines() if l.strip()}
        lost = pre_rows - post_rows
        return {"path": path, "handler": handler_name,
                "verdict": "LOSS" if lost else "CLEAN",
                "mode": "unique-row-set (guard-598)",
                "pre_rows": len(pre_rows), "post_rows": len(post_rows),
                "lost_rows": len(lost),
                "sample_lost": [r[:120] for r in list(lost)[:3]]}

    if handler_name == "merge_aspirations":
        pre_idx, post_idx = _goal_index(pre_recs), _goal_index(post_recs)
        unit = "goal"
    else:
        pre_idx, post_idx = _id_index(pre_recs), _id_index(post_recs)
        unit = "record"

    extractor = _goal_index if handler_name == "merge_aspirations" else _id_index
    arch_ids, arch_aliases = _companion_ids(path, extractor, post_sha)
    live_aliases = _displaced_aliases(post_idx) | _superseded_ids(post_idx)

    # A record is REACHABLE if it is in the live store, in its companion archive,
    # or is the old id of something the merge renumbered. Only the unreachable
    # are candidates for loss.
    # REACHABLE = still present, moved to the companion archive, renumbered by the
    # merge, or SUCCEEDED by a record that names it in origin_signal. Only what is
    # unreachable by all four is a candidate for loss. A goal the merge layer
    # tombstoned in archived_census.evicted_ids is reachable too, but it is kept
    # out of `reachable` here so the verdict can still COUNT it (absent_evicted):
    # an exemption that reports nothing cannot be told from a filter that eats loss.
    is_goal = unit == "goal"
    renumbered = _renumber_map(pre_idx, post_idx) if is_goal else {}
    evicted = _evicted_ids(post_recs) if is_goal else set()
    reachable = set(post_idx) | arch_ids | arch_aliases | live_aliases | set(renumbered)
    unreached = set(pre_idx) - reachable
    absent = sorted(unreached - evicted)
    expected, alarm = _classify_absent(pre_idx, absent)
    gained = sorted(set(post_idx) - set(pre_idx))
    regressions = _regressions(pre_idx, post_idx, renumbered)
    forks = [] if is_goal else _forks(pre_idx, post_idx)
    released = []
    if any(g["kind"] == "dropped_field" for g in regressions):
        base_sha, theirs_sha = _merge_inputs(sha, post_sha)
        if theirs_sha:
            regressions, released = _split_released(
                regressions, pre_idx, _side_index(base_sha, path, extractor),
                _side_index(theirs_sha, path, extractor))

    return {"path": path, "handler": handler_name,
            "verdict": "LOSS" if (alarm or regressions or forks) else "CLEAN",
            "mode": f"union-by-id ({unit})",
            "pre": len(pre_idx), "post": len(post_idx),
            "archived": len(arch_ids),
            "alias_and_successor_ids": len(arch_aliases | live_aliases),
            "absent_total": len(absent),
            "absent_evicted": len(unreached & evicted),
            "absent_expected_terminal": len(expected),
            "alarm_ids": alarm[:20], "alarm_count": len(alarm),
            "gained_count": len(gained),
            "regressions": regressions[:20],
            "regression_count": len(regressions),
            "released": released[:20], "release_count": len(released),
            "renumbered": [{"id": k, "to": v[0], "by": v[1]}
                           for k, v in sorted(renumbered.items())][:20],
            "renumber_count": len(renumbered),
            "forks": forks[:20], "fork_count": len(forks),
            "unparseable_lines": {"pre": pre_bad, "post": post_bad}}


def main(argv=None) -> int:
    try:
        return _main(argv)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        import traceback
        print(json.dumps({"ok": False, "rc": RC_INTERNAL,
                          "error": f"internal fault, NOT a loss verdict: "
                                   f"{type(exc).__name__}: {exc}",
                          "traceback": traceback.format_exc()[-1200:]}), file=sys.stderr)
        return RC_INTERNAL


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="merge-record-audit")
    ap.add_argument("pre_sha", nargs="?", default="ORIG_HEAD",
                    help="the pre-merge state (default: ORIG_HEAD)")
    ap.add_argument("--post", default=None,
                    help="the post-state to compare against. DEFAULT IS THE WORKING "
                         "TREE, which is what a just-ran merge leaves behind and is "
                         "the shape this audit is wired for. Pass a SHA only to "
                         "REPLAY an old merge — comparing an old pre-state against "
                         "today answers 'what changed since?', not 'did that merge "
                         "lose anything?', and every legitimate close, archive and "
                         "defer-clear in between reads as loss.")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    probe = _git("rev-parse", "--verify", f"{args.pre_sha}^{{commit}}")
    if probe.returncode != 0:
        print(json.dumps({"ok": False, "rc": RC_USAGE,
                          "error": f"cannot resolve pre-state {args.pre_sha!r}: "
                                   f"{probe.stderr.strip()[:200]}"}), file=sys.stderr)
        return RC_USAGE
    sha = probe.stdout.strip()

    post_sha = None
    if args.post:
        pp = _git("rev-parse", "--verify", f"{args.post}^{{commit}}")
        if pp.returncode != 0:
            print(json.dumps({"ok": False, "rc": RC_USAGE,
                              "error": f"cannot resolve post-state {args.post!r}"}),
                  file=sys.stderr)
            return RC_USAGE
        post_sha = pp.stdout.strip()

    handlers = _load_handlers()
    registered = len(handlers)
    driver = _load_driver_dispatch()
    handlers.update(driver)    # the driver dispatches these BEFORE the registry, so its rule decides
    by_base = _tracked_paths_for(set(handlers))
    results = []
    for base, paths in sorted(by_base.items()):
        hname = getattr(handlers[base], "__name__", str(handlers[base]))
        for p in paths:
            results.append(audit_store(sha, p, hname, post_sha))

    losses = [r for r in results if r["verdict"] == "LOSS"]
    # SCOPE, reported unconditionally: a runner reports what it RAN, never what it
    # declined to look for, and a registry entry with no tracked file on this box
    # is exactly the kind of absence that reads as coverage (guard-1760).
    scope = {
        "handlers_registered": registered,
        "driver_dispatched": sorted(driver),
        "basenames_tracked_here": len(by_base),
        "not_present_on_this_box": sorted(set(handlers) - set(by_base)),
        "audited": len(results),
        "clean": sum(1 for r in results if r["verdict"] == "CLEAN"),
        "skipped_absent_at_pre": sum(1 for r in results if r["verdict"] == "SKIPPED"),
        "not_audited_non_jsonl": sum(1 for r in results if r["verdict"] == "NOT-AUDITED"),
        "loss": len(losses),
    }
    payload = {"pre_sha": sha, "post_sha": post_sha or "<working tree>",
               "scope": scope, "stores": results}

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"═══ MERGE RECORD AUDIT — {sha[:12]} -> "
              f"{(post_sha[:12] if post_sha else 'working tree')} ═══")
        print(f"scope: {scope['audited']} store file(s) from {scope['handlers_registered']} "
              f"registered handlers + {len(scope['driver_dispatched'])} driver ledgers "
              f"({scope['basenames_tracked_here']} basenames tracked here); "
              f"{scope['clean']} clean, {scope['skipped_absent_at_pre']} skipped (absent at pre), "
              f"{scope['not_audited_non_jsonl']} not audited (non-JSONL), {scope['loss']} LOSS")
        for r in results:
            informational = (r.get("renumber_count") or r.get("absent_evicted")
                             or r.get("release_count") or r.get("peer_deleted_count"))
            if r["verdict"] == "CLEAN" and not informational:
                continue
            print(f"  [{r['verdict']}] {r['path']} ({r['handler']})")
            if r.get("reason"):
                print(f"      {r['reason']}")
            if r.get("alarm_count"):
                print(f"      {r['alarm_count']} NON-TERMINAL record(s) unreachable "
                      f"({r.get('absent_expected_terminal',0)} more were terminal at the "
                      f"pre-state and left via archival — expected, not loss):")
                for a in r.get("alarm_ids") or []:
                    print(f"        {a['id']} [{a.get('priority')}] status_at_pre="
                          f"{a.get('status_at_pre')} :: {a.get('title')}")
            if r.get("lost_rows"):
                print(f"      lost {r['lost_rows']} unique row(s); sample: {r.get('sample_lost')}")
            for g in (r.get("regressions") or []):
                print(f"      REGRESSION {g}")
            for g in (r.get("forks") or []):
                print(f"      FORK {g} — the stale half of a rule edit is live beside the edited one")
            if r.get("renumber_count"):
                print(f"      RENUMBER {r['renumber_count']} goal(s) re-id'd by the merge, "
                      f"judged at the new id (informational): {r.get('renumbered')[:5]}")
            if r.get("release_count"):
                print(f"      RELEASE {r['release_count']} field(s) cleared by the other side on "
                      f"purpose (informational, not loss): {r.get('released')[:5]}")
            if r.get("peer_deleted_count"):
                print(f"      PEER-DELETED {r['peer_deleted_count']} record(s) the other side removed "
                      "and the merge applied (informational, not loss)")
            if r.get("absent_evicted"):
                print(f"      EVICTED {r['absent_evicted']} goal(s) absent from live and archive but "
                      "tombstoned in archived_census.evicted_ids (informational, not loss)")
        if not losses:
            print("VERDICT: NOTHING LOST IN ANY STORE. Counts may move in either "
                  "direction — a dedup or re-serialization is not loss (guard-598).")
        else:
            print(f"VERDICT: GENUINE LOSS in {len(losses)} store(s) — restore the "
                  "dropped records/fields and READ THEM BACK (guard-424).")
    return RC_LOSS if losses else RC_OK


if __name__ == "__main__":
    sys.exit(main())
