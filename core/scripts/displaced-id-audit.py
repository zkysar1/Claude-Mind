#!/usr/bin/env python3
"""Audit stale references to ids reassigned by the collision-reid merge path.

THE DEFECT THIS MEASURES (g-115-6704). When two boxes independently mint the
same `guard-N`/`rb-N` for DIFFERENT records, `coordination_merge.py::
_merge_id_keyed_jsonl` keeps the earlier-`created` record at that id and moves
the loser to the next free id, stamping it `displaced_from: <the id it lost>`.
The merge is correct -- it preserves both RECORDS. Nothing preserves REFERENCES
to them.

WHY IT NEEDS A DETECTOR AT ALL. A stale reference here does not dangle. It
resolves cleanly to a real, well-formed, entirely unrelated record, so every
ordinary defense passes: the write succeeded, the read-back succeeded, the
reference is well-formed the whole time. The only way to see it is to ask
whether the cited id still MEANS what the citing text says it means.

READ-ONLY. Never rewrites a citation. Repair is a judgement call per site -- a
citation written AFTER a displacement correctly names the new occupant, and
nothing here can date a citation -- so the output is a work list for a reader,
not a patch. Exit 0 unless --strict.

  py -3 core/scripts/displaced-id-audit.py [--json] [--strict] [--all]

--all    also list the low-harm classes (reworded twins, dangling, evicted)
--strict exit 1 when any UNRELATED-class stale citation exists

CLASSES. NEAR-TWIN / UNRELATED: a text-bearing record sits at the old id.
DANGLING: nothing sits there and nothing explains why. EVICTED (g-115-14980): the
old id is a goal id an aspiration evicted after it completed or was skipped
(aspirations-evict-completed keeps only the id), the normal end of a winner. It
can only grow, so it is counted apart and never read as a defect: the deferrable
lane's DANGLING rule does not fire on it.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from collections import Counter
from datetime import datetime, timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

# : board channels are enumerated through the reader seam, never by
# hardcoding one filename per channel -- a citation audit that misses a segment
# under-reports, and an under-report here reads exactly like a clean audit.
from _board_paths import channel_paths
# : the census of goal ids an aspiration evicted (archived_census.
# evicted_ids), read through its one canonical reader, never re-parsed here.
from _goal_census import all_evicted_ids

TEXT_KEYS = ("rule", "title", "content", "text", "summary", "description",
             "failure_lesson", "name")
# An id claimed by >=SENTINEL_MIN_CLAIMS distinct records is a template default
# leaking into the field, not a real collision (measured: rb-001 claimed by 6
# records; guard-001 whose stored content is a literal /tmp path).
SENTINEL_MIN_CLAIMS = 3
# Token-overlap below this => the old id now means something unrelated. A
# heuristic, not ground truth; hand-verify a borderline row before acting.
UNRELATED_SIM = 0.25
# A never-displaced id that MUST be found, or the citation regex is broken and
# every zero below is meaningless (guard-2298: never trust an unverified zero).
CONTROL_ID = "guard-321"
# The archives of the only stores the collision-reid merge re-keys
# (coordination_merge merge_reasoning_bank / merge_guardrails /
# merge_pattern_signatures) are the ones refreshed before the scan. Of the
# rest (changelog, board, pipeline, aspirations: 237 MB together, measured on
# a fleet box) the first three are not known to carry a displaced record or
# the record now at its old id (). The aspirations archive does carry
# displaced records: 4 nested goals (..04, re-keyed to ..08),
# measured 2026-10-08 (). It is scanned without a refresh, so its
# local copy can lag the store copy; refreshing it was declined 2026-10-27 as
# measurement for its own sake. Add it to REID_ARCHIVES if that lag ever
# matters.
REID_ARCHIVES = ("reasoning-bank-archive.jsonl", "guardrails-archive.jsonl",
                 "pattern-signatures-archive.jsonl")


def _roots():
    from _paths import WORLD_DIR, META_DIR, PROJECT_ROOT, agents_root  # noqa: PLC0415
    return (pathlib.Path(WORLD_DIR), pathlib.Path(META_DIR),
            pathlib.Path(PROJECT_ROOT), agents_root())


def _skip(p: pathlib.Path, root: pathlib.Path) -> bool:
    # The excluded names count only BELOW the scanned root (). Read
    # on the absolute path they also matched the root's own ancestors, so a
    # root under any folder named temp (an agent's scratch home, where pytest's
    # tmp_path sits when TMPDIR points there) lost every file and the run
    # printed "no displacement events found".
    parts = p.relative_to(root).parts
    return (not p.is_file() or ".history" in parts
            or "__pycache__" in parts or "temp" in parts)


def _snippet(rec: dict) -> str:
    for k in TEXT_KEYS:
        v = rec.get(k)
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())[:120]
    return ""


def _created(rec: dict):
    """The record's creation stamp, whichever field its store uses.

    id-keyed stores split on the field name: guardrails/reasoning-bank/pattern
    signatures carry `created`; nested goal records in aspirations.jsonl carry
    `created_at` (g-115-8934); a board post carries `timestamp`, the moment it was
    posted, and no `created` (g-374-2825: every board row measured has the one and
    lacks the other). The clone determination compares STAMPS across stores, so it
    must read all three.
    """
    for k in ("created", "created_at", "timestamp"):
        v = rec.get(k)
        if isinstance(v, str) and v:
            return v
    return None


# ---- : the after-displacement split --------------------------------

# The collision-reid merge stamps `displaced_from` + a new `id` on the loser
# and, since , `displaced_at`, the moment of that first loss. It keeps
# the moved record's `created` and does NOT bump `last_modified`. A record
# displaced before that change carries no moment, and none is backfilled.
#
# For every pair, existing data proves a LOWER bound:
#   L = max(created of the record now at the OLD id, the moved record's created)
# because neither record could have collided before both existed, so D >= L.
# A citation then classifies, with C the citing line's creation stamp and T the
# creation stamp of what holds the citing text (a nested goal's own, else C):
#   T >= D  -> POST-displacement (only when the moved record carries D)
#   C <  L and not T >= L -> PRE-displacement (legitimate when written)
#   else    -> ambiguous
#   C missing -> undated
#
# Record lines are mutable (progress notes, field appends; _merge_goal's own
# docstring: completed/defer writes do not even bump last_modified), so a
# record's `created` bounds its CREATION, not when a given mention was appended.
# That makes T >= D sound -- no mention is older than what holds it -- and keeps
# a creation in [L, D) ambiguous even with D known: the mention may have been
# appended after the move. An aspirations line holds many goals, and a goal move
# copies a goal's old text into another aspiration, so only the goal bounds its
# text (_dated_parts), for `pre` as well as `post`: a goal filed at or after L
# inside a lane older than L was written while both records existed, so it reads
# ambiguous, never pre (). A goal with no stamp of its own keeps its
# line's, and `pre` still reads C, so a mention appended LATER to a record created
# before L can read pre: a limit older than D that no field closes, because
# nothing records when a mention was written. A D earlier than L is impossible,
# so it is ignored. So is a D equal to L: since  the merge writes the
# moved record's own created as D, which is L, and dates nothing (_hinge).
# Older events have no D and split on L alone, so they never read post: the
# tempting proxy, the earliest dated record citing the NEW id, is UNSOUND for
# the same mutability reason, and forcing such citations into `post` would
# manufacture false-broken rows in a read-only work list.
#
# Prose/code surfaces carry no per-citation date, so their citations are
# `undated` (undatable), never forced into a bucket. The split is ADDITIVE: the
# existing per-class citation totals and the where-sum invariant are unchanged.
SPLIT_BUCKETS = ("pre", "post", "ambiguous", "undated")

# ---- : the citations that could name the MOVED record --------------
#
# The merge keeps the earlier-created record at the id and moves the later one,
# so a citation written before the moved record existed names the occupant, and
# so does one written after the move. Only between the two can a citation mean
# the moved record by its old id. The move is dated only for a record that
# carries a real displaced_at (_hinge); otherwise the window closes
# STALE_WINDOW_H after the moved record was created. That length is a choice,
# not a measurement of how long a box holds an unmerged store.
STALE_WINDOW_H = 24


def _stamp_key(stamp: str):
    """Order ISO-8601 UTC stamps without a datetime dependency.

    The store stamps are naive-UTC `YYYY-MM-DDTHH:MM:SS` (the framework's
    timestamp posture), which sort lexicographically. A trailing `Z` or an
    offset, if ever present, would break that, so normalise to the bare form.
    Returns None for an unparseable stamp so the caller treats it as undated.
    """
    if not isinstance(stamp, str):
        return None
    s = stamp.strip()
    if s.endswith("Z"):
        s = s[:-1]
    # drop an explicit UTC offset (+00:00 / -05:30): stamps are naive-UTC here
    for m in ("+", "-"):
        i = s.rfind(m, 10)   # after the date's first '-'
        if i > 0 and s[i:].replace(":", "").isdigit():
            s = s[:i]
            break
    if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", s):
        return None
    return s.replace("T", " ")


def _strings(v):
    """Every decoded string in a parsed JSON value, keys included: ids are
    counted in decoded values, never in re-serialised text (guard-2180)."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield k
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def _decode_line(line, big, loose):
    """(rec, Counter) for one record-file line: the ids it cites, counted in its
    DECODED strings (guard-2180), and its dict (None for a torn or non-object line).

    A regex over the raw JSON misses an id that follows an escape: in `a\\ng-1`, `n`
    and `g` are both word characters, so `\\b` finds no boundary there, while the
    decoded text holds a real newline (g-374-2825: 7 such citations on the live
    stores). A line that does not parse keeps its raw count, so its citations stay
    counted. `loose`, `big` without its word boundaries, lets a line that cannot
    hold an id skip the decode. An id with an escape INSIDE it would be skipped
    too; none is (g-374-2825: of 103,312 skipped live lines, 3 carry an escaped
    ASCII character and none decodes to an id).
    """
    if not loose.search(line):
        return None, Counter()
    try:
        obj = json.loads(line)
    except Exception:
        return None, Counter(big.findall(line))
    return (obj if isinstance(obj, dict) else None), Counter(
        o for s in _strings(obj) for o in big.findall(s))


def _dated_parts(rec, stamp, oc, big):
    """[(text_stamp, counts)] for one record line, summing to `oc` ().

    A goal's text is dated by the goal's own creation; text outside the goals
    keeps the line's `stamp`. `oc` counts the line's DECODED strings (_decode_line),
    as the goals' counts here do, so the goals never hold more of an id than the
    line does and the parts sum to `oc`.
    """
    goals = rec.get("goals") if rec is not None else None
    if not isinstance(goals, list):
        return [(stamp, oc)]
    held = []
    for g in goals:
        if isinstance(g, dict):
            c = Counter(o for s in _strings(g) for o in big.findall(s) if o in oc)
            if c:
                held.append((_stamp_key(_created(g)), c))
    total = sum((c for _, c in held), Counter())
    parts = [*held, (stamp, oc - total)]      # positive counts only
    return [(s, c) for s, c in parts if c]


def _classify(cite_stamp, lower, moment, text_stamp):
    """One dated citation against a pair's hinge (see module header).

    `lower` is the displacement's LOWER bound and `moment` its stamped time D
    (each normalised, or None). `cite_stamp` is the citing line's creation and
    `text_stamp` that of what holds the citing text (_dated_parts). text_stamp
    >= D is `post`; otherwise a missing cite_stamp is `undated`, cite_stamp <
    lower is `pre` unless the text is itself no older than lower (a goal filed
    after both records existed, inside an older lane), and the rest is
    `ambiguous`. Without D nothing is `post`.
    """
    if moment is not None and text_stamp is not None and text_stamp >= moment:
        return "post"
    # : the citing line may carry no creation stamp (an aspiration
    # row without created/created_at), but the text it holds is stamped by what
    # holds it (_dated_parts: a goal's own created_at, else the line stamp).
    # That text stamp dates the citation when the line's is missing, so the
    # citation splits pre/ambiguous on it instead of falling to undated.
    cite_stamp = cite_stamp if cite_stamp is not None else text_stamp
    if cite_stamp is None:
        return "undated"
    if (lower is not None and cite_stamp < lower
            and not (text_stamp is not None and text_stamp >= lower)):
        return "pre"
    return "ambiguous"


def _is_calendar_time(key: str) -> bool:
    """Whether a _stamp_key value names a real time (month 1-12, a day that
    month has, hour below 24): the merge's no-creation fallback writes digits
    shaped like a stamp, such as 4268-30-91 37:87:08."""
    try:
        datetime.strptime(key[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return True


def _in_window(stamp, lower, moment):
    """Whether a citation dated `stamp` could name the moved record ().

    All three are _stamp_key values, or None: see the STALE_WINDOW_H note.
    """
    if stamp is None or lower is None or stamp < lower or not _is_calendar_time(lower):
        return False
    if moment is None:
        start = datetime.strptime(lower[:19], "%Y-%m-%d %H:%M:%S")
        moment = (start + timedelta(hours=STALE_WINDOW_H)).strftime("%Y-%m-%d %H:%M:%S")
    return stamp < moment


def _self_refs(rec, stamp):
    """(holder stamp, value) of each `id` and `displaced_from` field of a line's
    record and of its nested goals: a record naming ITSELF, or the id it lost,
    is not a citation a reader can follow into the wrong record (g-306-814).
    Holders are dated as _dated_parts dates their text."""
    if rec is None:
        return
    goals = rec.get("goals") if isinstance(rec.get("goals"), list) else []
    holders = [(stamp, rec)] + [(_stamp_key(_created(g)) or stamp, g)
                                for g in goals if isinstance(g, dict)]
    for held_at, holder in holders:
        for field in ("id", "displaced_from"):
            if isinstance(holder.get(field), str):
                yield held_at, holder[field]


def _hinge(r, occ_meta):
    """(lower, source, moment) for one displacement event.

    lower = max(created of the record now at the OLD id, the moved record's own
    created) -- both had to exist before the collision could resolve, so the
    displacement is no earlier than this. moment = the moved record's own
    displaced_at, or None: events from before g-374-665 carry none, and a stamp
    is believed only when it is a real time LATER than lower. A stamp at lower
    is what the merge writes since g-378-18641 (the moved record's own created,
    and the moved record is the later-created one), so it says nothing about
    when the move happened: believed, it read every citation written between
    the moved record's creation and the merge as post, a stale citation passed
    as correct. A stamp that is no calendar time is the merge's fallback for a
    record with no creation field. With neither creation stamp nor moment,
    every dated citation reads ambiguous.
    """
    cand = []
    oldm = occ_meta.get(r["old"])
    if isinstance(oldm, dict):
        oc = _stamp_key(oldm.get("created"))
        if oc:
            cand.append(oc)
    nc = _stamp_key(r.get("new_created"))
    if nc:
        cand.append(nc)
    lower = max(cand) if cand else None
    moment = _stamp_key(r.get("new_displaced_at"))
    if moment is not None and _is_calendar_time(moment) \
            and (lower is None or moment > lower):
        return (lower, "displaced_at", moment)
    return (lower, "lower-bound" if lower else "none: no creation stamps", None)


def _toks(s: str) -> set:
    return set(re.findall(r"[a-z0-9]{4,}", (s or "").lower()))


def _sim(a: str, b: str) -> float:
    A, B = _toks(a), _toks(b)
    return len(A & B) / len(A | B) if (A | B) else 0.0


def _trie_alternation(words) -> str:
    """Regex source matching any of `words`, built as a trie ().

    A flat `a|b|c` alternation tries every word at every candidate position: over the 368 MB
    this audit sweeps, its 101 ids cost 29.6 s (one fleet box, 6.8.0-142-generic). The same
    ids as a trie -- a shared prefix is matched once, and a word that is the prefix of a longer
    one ends in an optional group, so the longer is tried first -- cost 6.7 s and returned the
    same list for every one of 21,782 files. A function rather than inline because
    test_displaced_id_audit pins that equality on overlapping ids."""
    root = {}
    for w in words:
        node = root
        for ch in w:
            node = node.setdefault(ch, {})
        node[""] = True

    def emit(node):
        branches = [re.escape(ch) + emit(node[ch]) for ch in sorted(k for k in node if k)]
        if not branches:
            return ""
        if len(branches) == 1 and "" not in node:
            return branches[0]
        return "(?:" + "|".join(branches) + ")" + ("?" if "" in node else "")

    return emit(root)


def _nested_goal_records(rec: dict):
    """Yield the goal dicts nested INSIDE one top-level record.

    g-115-11630 (item 1): in aspirations.jsonl the top-level records are
    ASPIRATIONS and the goals sit nested in `goals[]`, so a goal's
    `displaced_from` (and its id/occupancy snippet) lived below the scan.
    The collision-reid merge re-keys the nested goal, not the aspiration,
    which is why the nesting must be walked, not assumed flat.
    """
    goals = rec.get("goals")
    if isinstance(goals, list):
        for g in goals:
            if isinstance(g, dict):
                yield g


def _iter_records(p: pathlib.Path):
    """Yield every record in a JSONL store: each top-level row PLUS the goal
    dicts nested inside `goals[]` (g-115-11630). Streams line by line."""
    with open(p, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue        # torn line: skipped, never rewritten
            if not isinstance(rec, dict):
                continue
            yield rec
            yield from _nested_goal_records(rec)


def _determine(r, occ_rec):
    """(clone_check, reason) for one event -- the goal's both-conditions rule.

    g-115-8934. An event is a CLONE iff (A) the record now at the OLD id has
    displaced_from absent (it never moved) AND (B) the moved record's created
    stamp equals that record's created (same instant, written twice). Both are
    required -- the goal's counterexample guard-343 -> guard-388 fails A/B
    (differing stamps) and IS a true displacement.

    MEASURED PRECISION CAVEAT (bravo, 2026-09-21, this goal's
    progress_note): on 31 live UNRELATED events, condition A was a CONSTANT
    (the displacement pointer is written on the SUCCESSOR, never on the id
    left behind), so the rule collapses to created-equality -- and all six
    created-equal events there were GENUINE re-ids (0/6 clones), because a
    re-id preserves the moved record's created stamp. clone_check is therefore
    a CANDIDATE marker for a reader to verify, never a work-queue exemption:
    the split reports it, nothing here suppresses a row on its strength.
    """
    old = occ_rec.get(r["old"])
    new_created = r.get("new_created")
    if old is None:
        return ("undetermined",
                "the old id has no text-bearing record in the scan, so "
                "condition A (old.displaced_from absent) is unreadable")
    old_df = old.get("df")
    old_created = old.get("created")
    if old_df is None and new_created is not None and old_created is not None \
            and new_created == old_created:
        return ("clone_candidate",
                "both conditions: old.displaced_from absent AND created stamps "
                "equal ({}). CANDIDATE ONLY -- measured 0/6 precision on "
                "UNRELATED events (g-115-8934): a re-id preserves created, and "
                "the pointer lives on the successor, so condition A is a "
                "constant. Verify before treating the old id's citations as "
                "correct.".format(new_created))
    if old_df is not None:
        return ("true_displacement",
                "condition A fails: the record at the old id carries "
                "displaced_from={!r} (it was itself a successor)".format(old_df))
    if new_created is None or old_created is None:
        return ("true_displacement",
                "created stamps unreadable (new={!r} old={!r}) -- the "
                "both-conditions rule cannot be met".format(
                    new_created, old_created))
    return ("true_displacement",
            "created stamps differ (new={} old={}) -- the goal's "
            "counterexample shape".format(new_created, old_created))


def collect(world, meta, agents=None, evicted=None):
    """-> (pairs, occupancy, occupant_meta, stats). Streams; never loads a
    store whole.

    `evicted` (g-115-14980), when a set is passed, is filled IN PLACE with every
    goal id any scanned aspiration lists in archived_census.evicted_ids, so the
    4-tuple callers unpack is unchanged.

    `occupant_meta` (g-115-8934) maps an id to the FIRST text-bearing record's
    {"df": displaced_from-or-None, "created": stamp-or-None} -- the same
    slot semantics as `occupancy` (first textful record wins), so the clone
    determination reads the old id's own record, not a sidecar's empty row.

    Scans `world` and `meta` JSONL, PLUS (g-115-11630 item 1) each agent's
    aspirations.jsonl under `agents` — the world queue and every agent queue.
    Nested `goals[]` inside an aspiration record are walked (see
    _nested_goal_records). Only the collision-reid stores carry a displaced
    record or the occupant, so the agent queue (aspirations.jsonl) is the only
    agent file pulled in — not the whole agents/ tree, which is large and
    carries no reid-merged record.
    """
    from _fresh_read import refresh_for_read  # noqa: PLC0415
    pairs, occ, occ_meta = [], {}, {}
    n_rec = n_byte = 0
    roots = [world, meta]
    if agents is not None:
        roots.append(agents)
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.jsonl")):
            if _skip(p, root):
                continue
            # : under the agents root, only the per-agent queue
            # (aspirations.jsonl) can hold a reid-merged record.
            if root is agents and p.name != "aspirations.jsonl":
                continue
            if p.name in REID_ARCHIVES:
                # The eager pull never re-pulls an archive ().
                refresh_for_read(p, label="displaced-id-audit")
            try:
                n_byte += p.stat().st_size
            except OSError:
                continue
            for rec in _iter_records(p):
                n_rec += 1
                if evicted is not None:
                    evicted.update(all_evicted_ids(rec))
                rid = rec.get("id")
                if isinstance(rid, str):
                    snip = _snippet(rec)
                    # Only a record carrying TEXT can describe what an id
                    # now MEANS. A text-less row must not win the slot: a
                    # `*-utilization` sidecar sorts BEFORE its content
                    # store ("-" < "."), so first-wins locked in "" and
                    # every displaced id owning a utilization row scored
                    # _sim()==0.0 -> UNRELATED. Measured 2026-09-19: 70 of
                    # 76 ids and 4633 of 4669 reported stale citations
                    # were phantom (). An id with no textful
                    # record anywhere now reads DANGLING, which is what it
                    # is. The positive control below does NOT cover this:
                    # it validates the citation regex, not occupancy.
                    if snip:
                        occ.setdefault(rid, snip)
                        dfv = rec.get("displaced_from")
                        occ_meta.setdefault(rid, {
                            "df": dfv if isinstance(dfv, str) and dfv else None,
                            "created": _created(rec)})
                df = rec.get("displaced_from")
                if isinstance(df, str) and df and isinstance(rid, str):
                    pairs.append({"old": df, "new": rid,
                                  "store": p.name, "moved": _snippet(rec),
                                  # the moved record's own stamp (condition B
                                  # compares it against the old id's record)
                                  "new_created": _created(rec),
                                  # the moment of the move, when stamped
                                  "new_displaced_at": rec.get("displaced_at")})
    # : one displacement is one event. The same displaced record can sit
    # in a store AND its archive (a live aspiration row and the archive copy of the
    # same aspiration), which read as two events and doubled the citations they
    # sum (15 events = 10 pairs). Key on (old, new) and keep the LIVE copy.
    uniq = {}
    for pr in pairs:
        key = (pr["old"], pr["new"])
        cur = uniq.get(key)
        if cur is None or (cur["store"].endswith("-archive.jsonl")
                           and not pr["store"].endswith("-archive.jsonl")):
            uniq[key] = pr
    pairs = list(uniq.values())
    for r in pairs:
        r["clone_check"], r["clone_check_reason"] = _determine(r, occ_meta)
    return pairs, occ, occ_meta, {"records": n_rec, "bytes": n_byte}


def surfaces(world, repo, agents=None):
    """Yield (label, path, relpath) for every file a citation could sit in.

    `relpath` is the file's path RELATIVE TO ITS SURFACE ROOT, not the basename
    (g-115-11662): a basename here collapsed 80 same-named SKILL.md files into
    ONE where entry, so the where-list under-reported the citations total. With
    relpath, two same-named files in different directories are two distinct
    entries and the sum of their counts equals the citation total.

    g-115-11630 (item 2) adds two surfaces where stale citations of a displaced
    id actually sit: `world/scripts` (code, like core/scripts) and each agent's
    `experience` .md (ZDS counted 10 and 20 there).
    """
    specs = [("tree", world / "knowledge", ("*.md", "*.yaml")),
             ("world-conventions", world / "conventions", ("*.md",)),
             ("world-scripts", world / "scripts", ("*.py", "*.sh")),
             ("core-config", repo / "core/config", ("*.md", "*.yaml")),
             ("rules", repo / ".claude/rules", ("*.md",)),
             ("skills", repo / ".claude/skills", ("*.md",)),
             ("scripts", repo / "core/scripts", ("*.py", "*.sh"))]
    if agents is not None and agents.is_dir():
        for adir in sorted(agents.iterdir()):
            exp = adir / "experience"
            if exp.is_dir():
                specs.append((f"experience:{adir.name}", exp, ("*.md",)))
    seen = set()
    for label, root, pats in specs:
        if not root.is_dir():
            continue
        for pat in pats:
            for p in root.rglob(pat):
                if _skip(p, root) or p in seen:
                    continue
                seen.add(p)
                try:
                    rel = p.relative_to(root).as_posix()
                except ValueError:
                    rel = p.name
                yield label, p, rel
    claude_md = repo / "CLAUDE.md"
    if claude_md.is_file():
        yield "CLAUDE.md", claude_md, "CLAUDE.md"
    for name in ("guardrails.jsonl", "reasoning-bank.jsonl",
                 "aspirations.jsonl", "pipeline.jsonl"):
        p = world / name
        if p.is_file():
            yield "records", p, name
    # Board channels: one NAME can be several FILES. `channel_paths` already
    # filters to files that exist, so no `is_file()` re-check is needed.
    # `include_archive=False` preserves today's scanned set exactly -- the
    # archives were never scanned here, and widening the corpus of a citation
    # audit is a different decision from making it segment-correct.
    for channel in ("findings", "coordination", "general"):
        for bp in channel_paths(world / "board", channel,
                                include_archive=False):
            yield "records", bp, bp.name


def cite_file(text, big, by_old, label, rel, counts=None):
    """Count the control + cite the sites in one file's text ().

    Returns the control-id hits found (main() sums them). A site is cited by
    a per-file-DISTINCT `rel` (its path relative to the surface root), never
    by basename: a basename collapsed 80 same-named SKILL.md files into ONE
    where entry and under-reported the citations total. With a distinct rel,
    two same-named files in different directories are two where entries, and
    the sum of the per-entry counts equals `citations` for the id.

    `counts` stands in for the raw count of `text` when the caller counted its ids
    another way: a record file is counted per DECODED line (_decode_line,
    g-374-2825).
    """
    ctrl = 0
    for tok, n in (Counter(big.findall(text)) if counts is None else counts).items():
        if tok == CONTROL_ID:
            ctrl += n
            continue
        for r in by_old[tok]:
            r["citations"] += n
            r["where"].append(f"{label}:{rel}({n})")
    return ctrl


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()

    world, meta, repo, agents = _roots()
    evicted = set()
    pairs, occ, _occ_meta, stats = collect(world, meta, agents, evicted=evicted)

    claims = Counter(p["old"] for p in pairs)
    sentinels = {o for o, n in claims.items() if n >= SENTINEL_MIN_CLAIMS}
    real = [p for p in pairs if p["old"] not in sentinels]

    for r in real:
        now = occ.get(r["old"])
        r["now_at_old_id"] = now or ""
        if now is None:
            # Nothing sits at the old id. An id an aspiration evicted is the normal
            # end of a completed or skipped winner (): EVICTED, benign.
            # DANGLING is what nothing explains.
            r["cls"] = "EVICTED" if r["old"] in evicted else "DANGLING"
        elif _sim(r["moved"], now) >= UNRELATED_SIM:
            r["cls"] = "NEAR-TWIN"
        else:
            r["cls"] = "UNRELATED"
        r["citations"], r["where"] = 0, []

    by_old = {}
    for r in real:
        by_old.setdefault(r["old"], []).append(r)
    if not by_old:
        print("displaced-id-audit: no displacement events found.")
        return 0

    ids_rx = _trie_alternation([*by_old, CONTROL_ID])
    big = re.compile(r"\b(" + ids_rx + r")\b")
    loose = re.compile(ids_rx)   # no word boundary: what a line must hold to be decoded

    ctrl = nfiles = nbytes = 0
    rec_files = []        # record-surface files: the only lines with a stamp
    for label, p, rel in surfaces(world, repo, agents):
        try:
            t = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        nfiles += 1
        nbytes += len(t)
        counts = None
        if label == "records":
            rec_files.append((rel, p))
            # ids are counted in DECODED lines here and in the split below, so the
            # two agree by construction (guard-2180, )
            counts = Counter()
            for ln in t.splitlines():
                counts.update(_decode_line(ln, big, loose)[1])
        ctrl += cite_file(t, big, by_old, label, rel, counts)
    for r in real:
        r["where"] = sorted(set(r["where"]))

    # ---- : the after-displacement split (ADDITIVE) ----------------
    # One read over the RECORD surfaces -- the only lines that carry a
    # creation stamp, hence the only lines that can DATE a citation.
    # Prose/code surfaces have no per-citation date, so their citations
    # land in `undated` straight from the where list. Classification is
    # PER-EVENT: a shared old id cited by several displacement events is
    # split against each event's own lower bound, not one averaged hinge.
    windows = []                   # per event: record file -> in-window citations
    for r in real:
        r["split"] = {b: 0 for b in SPLIT_BUCKETS}
    for r in real:
        lo, src, moment = _hinge(r, _occ_meta)
        r["split"]["hinge"] = {"lower": lo, "source": src}
        if moment is not None:
            r["split"]["hinge"]["moment"] = moment
        windows.append((r, lo, moment, Counter()))
    by_old_window = {}
    for r, lo, moment, counts in windows:
        by_old_window.setdefault(r["old"], []).append((lo, moment, counts))
    lines = []                     # (stamp, text_stamp, old_counts)
    line_total = Counter()         # (rel, old_id) -> citations seen line-by-line
    for rel, p in rec_files:
        try:
            t = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in t.splitlines():
            rec, counted = _decode_line(line, big, loose)   # torn line: rec None, undated
            oc = Counter({o: n for o, n in counted.items() if o != CONTROL_ID})
            if not oc:
                continue           # no candidate id in this line, or only the control id
            stamp = _stamp_key(_created(rec)) if rec is not None else None
            for tok in oc:
                line_total[(rel, tok)] += oc[tok]
            # : _dated_parts dates goal-held citations by the goal's
            # own created_at even when the event carries no moment D (the old
            # `stamped` gate only mattered for post detection; pre/ambiguous
            # dating by goal stamp must not depend on it).
            parts = _dated_parts(rec, stamp, oc, big)
            lines.extend((stamp, ts, part) for ts, part in parts)
            # : the same parts, kept only inside each event's window,
            # less the fields in which a record names itself.
            for ts, part in parts:
                for tok, n in part.items():
                    for lo, moment, counts in by_old_window.get(tok, ()):
                        if _in_window(ts or stamp, lo, moment):
                            counts[rel] += n
            for held_at, tok in _self_refs(rec, stamp):
                for lo, moment, counts in by_old_window.get(tok, ()):
                    if _in_window(held_at, lo, moment):
                        counts[rel] -= 1
    for stamp, text_stamp, oc in lines:
        for tok, n in oc.items():
            for r in by_old.get(tok, ()):
                h = r["split"]["hinge"]
                r["split"][_classify(stamp, h["lower"], h.get("moment"),
                                     text_stamp)] += n
    for r, _lo, _moment, counts in windows:
        r["window_where"] = sorted("records:{}({})".format(rel, n)
                                   for rel, n in counts.items() if n > 0)
    # Undatable surfaces: every citation on a non-record surface file.
    for r in real:
        for w in r["where"]:
            lbl = w.split(":", 1)[0]
            m = re.search(r"\((\d+)\)$", w)
            if m and lbl != "records":
                r["split"]["undated"] += int(m.group(1))
    # Loud on any disagreement: the line-by-line sum must equal the file-text
    # count per (file, old id), and the four buckets must sum to citations.
    for r in real:
        for w in r["where"]:
            m = re.match(r"records:([^(:]+)\((\d+)\)$", w)
            if not m:
                continue
            rel, total = m.group(1), int(m.group(2))
            if line_total.get((rel, r["old"]), 0) != total:
                r["split"]["line_total_mismatch"] = (
                    "{}: {} (where) vs {} (line pass)".format(
                        rel, total, line_total.get((rel, r["old"]), 0)))
        s = r["split"]
        if sum(s[b] for b in SPLIT_BUCKETS) != r["citations"]:
            s["bucket_sum_mismatch"] = "{} != {}".format(
                sum(s[b] for b in SPLIT_BUCKETS), r["citations"])

    bad = sorted((r for r in real if r["cls"] == "UNRELATED" and r["citations"]),
                 key=lambda r: -r["citations"])

    # : --json emits the PRECOMPUTED per-class citation sums beside
    # the raw events, so a caller can quote a labelled quantity instead of
    # hand-summing `events[].citations` -- where the class choice is invisible
    # (ZDS  published a 3-7x delta from differencing UNRELATED against
    # the all-class total). The TEXT headline below is UNRELATED-only and
    # equals citations_by_cls["UNRELATED"] by construction.
    citations_by_cls = {c: sum(r["citations"] for r in real if r["cls"] == c)
                        for c in ("UNRELATED", "NEAR-TWIN", "DANGLING", "EVICTED")}
    citations_total = sum(citations_by_cls.values())

    if a.json:
        print(json.dumps({"control_hits": ctrl, "scan": stats,
                          "surface_files": nfiles, "surface_bytes": nbytes,
                          "sentinels": sorted(sentinels),
                          "citations_by_cls": citations_by_cls,
                          "citations_total": citations_total,
                          "events": real}, indent=1))
        return 1 if (a.strict and bad) else (2 if not ctrl else 0)

    print("=== displaced-id audit ===")
    print("  scanned {} records / {} bytes".format(stats["records"],
                                                   stats["bytes"]))
    print("  swept   {} files / {} bytes".format(nfiles, nbytes))
    print("  [positive control] {} = {} citations {}".format(
        CONTROL_ID, ctrl,
        "OK" if ctrl else "*** REGEX BROKEN - RESULTS MEANINGLESS ***"))
    print("  evicted goal ids known: {} (aspiration archived_census)".format(
        len(evicted)))
    if sentinels:
        print("  sentinel ids excluded: " + ", ".join(sorted(sentinels)))
    for cls, n in Counter(r["cls"] for r in real).most_common():
        print("  {:10s} {}".format(cls, n))
    # : split the two work-list classes by the per-event
    # clone/true-displacement determination. ADDITIVE: the raw per-class
    # totals above are unchanged and nothing is suppressed -- a
    # clone_candidate row still reports its citations (0/6 measured
    # precision on UNRELATED; re-ids preserve created, so the marker is a
    # candidate for a reader, not an exemption).
    for cls in ("UNRELATED", "NEAR-TWIN"):
        rows = [r for r in real if r["cls"] == cls]
        if not rows:
            continue
        det = Counter(r.get("clone_check") or "undetermined" for r in rows)
        parts = "  ".join("{} {}".format(n, k)
                          for k, n in det.most_common())
        print("  {:10s} by determination: {}".format(cls, parts))
        cand = det.get("clone_candidate", 0)
        if cand:
            print("     ({} are clone CANDIDATES -- created stamps equal and the "
                  "old id never moved; measured 0/6 on live UNRELATED, so "
                  "verify before treating their citations as correct)"
                  .format(cand))
    # : the after-displacement split. ADDITIVE: everything above it is
    # byte-unchanged. Prose/code surfaces carry no per-citation date, so their
    # citations read undated; the per-event split and hinge are in --json.
    agg = Counter()
    for r in real:
        for b in SPLIT_BUCKETS:
            agg[b] += r["split"][b]
    print("\n  SPLIT OF OLD-ID CITATIONS VS DISPLACEMENT TIME: "
          + " | ".join("{} {}".format(agg[b], b) for b in SPLIT_BUCKETS)
          + "\n     (post needs the moment, the moved record's displaced_at; "
            "events without one split on the lower bound alone; prose/code "
            "surfaces are undatable => undated)")
    for r in real:
        s = r["split"]
        for k in ("line_total_mismatch", "bucket_sum_mismatch"):
            if k in s:
                print("     *** SPLIT INCONSISTENCY {} -> {}: {}".format(
                    r["old"], r["new"], s[k]))
    print("\n  STALE CITATIONS OF UNRELATED-CLASS IDS: {} across {} ids".format(
        sum(r["citations"] for r in bad), len(bad)))
    for r in bad:
        h = r["split"]["hinge"]
        print("\n  {} -> {}   {} citations".format(
            r["old"], r["new"], r["citations"]))
        print("     cited text expects : {!r}".format(r["moved"][:74]))
        print("     but now resolves to: {!r}".format(r["now_at_old_id"][:74]))
        print("     split: {}   (hinge {} L={}{})".format(
            " | ".join("{} {}".format(r["split"][b], b) for b in SPLIT_BUCKETS),
            h["source"], h["lower"] or "-",
            " D=" + h["moment"] if h.get("moment") else ""))
        print("     in: " + ", ".join(r["where"][:6]))
    if a.all:
        for cls in ("NEAR-TWIN", "DANGLING", "EVICTED"):
            rows = [r for r in real if r["cls"] == cls and r["citations"]]
            print("\n  --- {} ({} citations) ---".format(
                cls, sum(r["citations"] for r in rows)))
            for r in rows:
                print("    {} -> {}  {}".format(r["old"], r["new"],
                                                r["citations"]))
    if not ctrl:
        return 2
    return 1 if (a.strict and bad) else 0


if __name__ == "__main__":
    sys.exit(main())
