#!/usr/bin/env python3
"""Probe whether a temp artifact's intended EFFECT already landed in its store.

WHY THIS EXISTS (g-115-3089, near-miss in g-001-345)
----------------------------------------------------
`/drain-temp` Phase 2 step 3 routes each temp doc to a store OR to DISCARD.
The DISCARD branch had no scripted check: it rested entirely on the LLM reading
the artifact and judging it spent. That is the one branch where a wrong call is
silent and effectively irreversible -- the doc lands in temp/drained/ and nothing
re-examines it.

The motivating near-miss: `poig_batch.json` (100 tree nodes staged for poignancy
scoring) read exactly like spent compute scratch. Probing two target nodes showed
`poignancy=None` -- it was UNAPPLIED work, the staged input for a still-pending
recurring goal. It survived only because someone probed the target store by hand.

DESIGN: PROBE THE EFFECT, NOT THE EXISTENCE
-------------------------------------------
The question is never "does something with this name exist" -- it is "did the
change this payload describes actually land". For an ADD-shaped payload those
coincide (the effect IS the record). For a BATCH/UPDATE payload they do not: the
target node exists either way, and only the FIELD distinguishes applied from
staged. Reading existence there produces a confident false `encoded`, which is
exactly the discard this script is meant to block.

Corollary trap, called out in the goal: `tree-find-node.sh` returns a PROJECTION
(depth/file/key/node_type/score/summary). A field like `poignancy` is absent from
that output for EVERY node, applied or not -- so reading the projection as
"field missing" would be a false confirm in the other direction. The tree lane
here reads the node's own front matter, never the projection.

VERDICTS
--------
  encoded  -- the effect is present in the store. DISCARD is safe.
  derived  -- the document is a COPY of store state (store_snapshot,
              selector_output, empty_list). POSITIVE but NON-ASSERTING: the
              durable record is the store itself, so nothing here is looked
              up and DISCARD is safe by that identity alone (g-115-10961).
              It permits discard without claiming any store state -- which is
              what guard-6117 allows (the guard forbids using `unknown` to
              license a positive; a positive that asserts nothing about
              landed work is a different instrument).
  absent   -- the payload's effect is NOT in the store. DISCARD MUST BE BLOCKED;
              this is unapplied work.
  unknown  -- shape unrecognised, store unreadable, or the effect field could not
              be identified. Falls back to LLM judgement. wm_slot_capture
              ALWAYS lands here (guard-6117's un-adjudicated class).

FAIL-OPEN BY CONSTRUCTION. Every failure path returns `unknown`, never `absent`.
An `absent` blocks a drain, so a probe bug that emitted `absent` would wedge the
drain lane; a probe bug that emits `unknown` merely restores today's behaviour.
This is the ARMING asymmetry in the checker-input-assumption-defects tree node:
arming an inert checker inverts the harm rather than fixing it.

SHAPE POPULATIONS ARE MEASURED, NOT ASSUMED (echo, 2026-08-01, n=366 json
+ 27 md in one live temp root). Recorded so a later reader can tell a lane that
finds nothing from a lane that scans nothing:
    goal        82     reasoning_bank  40     guardrail  21
    experience  15     trace_md        26     tree_batch  1
    tree single-object (key+summary):  0   <-- the goal's prose proposed this
                                             shape; it has NO live population.
The `tree_batch` discriminator requires `key` AND a tree co-field: 4 arrays in
the corpus carry a bare `key`, and 3 of them are e-mail alert records where the
token is coincidental. Keying on `key` alone would misclassify 75% of that lane.

LIST SUB-SHAPES (g-115-10961)
-----------------------------
`query_capture` used to be a CATCH-ALL: every top-level list that was not a
tree batch. Measured over 2890 alpha temp docs (2026-09-25) the probe
returned 524 of them, and a first-element split of those 524 showed the label
hides populations with OPPOSITE discard semantics:

    store-record dumps (goal records carrying alloc_nonce, asp- records): 376
    goal-selector candidate lists (aspiration_id + score/breakdown):      65
    empty lists:                                                          12
    wm-slot captures / list-wrapped goal payloads:                       71
    other (true query output):                                            ...

By BYTES the store dumps are the head of the size distribution (guard-5579),
and by SEMANTICS the wm-slot captures are guard-6117's un-adjudicated class,
which must never be cleared on shape. One label cannot carry both. So
`classify` now splits a list by its FIRST ELEMENT into the sub-shapes
`store_snapshot` / `selector_output` / `empty_list` / `wm_slot_capture` /
`payload_list`, each with its own probe. Two verdicts are involved and only
one new one:

    derived -- a POSITIVE, NON-ASSERTING verdict: the document is a copy of
               store state (or a re-derivable output of a query over it), so
               the durable record is the store itself and the dump carries
               nothing the store plus .history does not. DISCARD IS SAFE by
               that identity alone; no store lookup is claimed.
    unknown -- still the fail-open default: `wm_slot_capture` ALWAYS probes
               to `unknown`. It never receives a discard-permitting verdict
               (encoded / derived), so guard-6117's un-adjudicated class
               cannot be cleared on shape; only a human-style read can.

The sub-shape tests run BEFORE the `tree_batch` test: a retrieval row
({key, score, file, depth, summary}) carries a tree co-field and would
otherwise be probed as unapplied tree work -- measured mis-type in the
harmful direction (zeta relay, 2026-09-30: agents/zeta/temp/tf-email.json
returned `absent` for a pure READ capture). A retrieval row's `score` (and
`depth`) is the discriminator: a tree write payload never carries either.
"""

import argparse
import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(REPO, "core", "scripts")
TIMEOUT = 120

# : the goal-id grammar has ONE source (goal_id_patterns.py). This
# script had TWO hand-copies of it, both narrower than the store's real ids
# (1-3 digit asp; real 1-2 digit ids exist, e.g. g-74-1543). GOAL_ID_IN_TEXT_WIDE
# is the word-boundary scan; GOAL_ID_FM_CAPTURE is the `^goal_id:` front-matter
# capture (the group still holds the bare id). The wide-asp forms carry this
# site's OWN acceptance set plus the ids it was silently dropping.
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
from goal_id_patterns import (  # noqa: E402  
    GOAL_ID_FM_CAPTURE as _FM_GOAL_ID_RE,
    GOAL_ID_IN_TEXT_WIDE as GOAL_ID_RE,
)

# Message-scratch filename shapes (). These files' DURABLE artifact is
# a sent message -- a submitted PR, a row in world/board/*.jsonl, an outbound
# mail -- NOT an experience record. Judging them by the experience store asks
# the wrong store and returns a confident `absent`, which blocks discard
# forever: 24 of the 49 absent .md under agents/bravo/temp (49%) were this
# shape (measured 2026-08-12, bravo). The direction is fail-safe (a false
# absent over-retains and never destroys), which is why this is a convergence
# defect rather than a data-loss one.
_MESSAGE_SCRATCH_RE = re.compile(
    r"^(notify-|pr-body-|board-|reply-|ack-|forge-notice-|coord-|stop-email)"
    r"|(-pr-body)\.md$",
    re.I,
)

# A goal id in the BODY is usually a CITATION, not the owner -- measured 4 of 4
# by echo (2026-08-21, ): every first-token id named a goal the
# file was merely referencing, and all 4 files had in fact landed. So prefer the
# FILENAME, then front-matter `goal_id:`, and treat a body-only id as weak.
# : `_FM_GOAL_ID_RE` is imported above from goal_id_patterns.py
# (GOAL_ID_FM_CAPTURE); its capture group still holds the bare id.


def _front_matter(body):
    """Return ONLY the leading YAML front-matter block, or "" if there is none.

    Scoping is load-bearing, not tidiness. `_FM_GOAL_ID_RE` carries re.M so its
    `^` matches EVERY line start; run against the whole document it promotes any
    body line beginning `goal_id:` -- prose, or a line inside a fenced code block
    -- to front-matter provenance and a DEFINITE verdict. That is the exact
    citation-treated-as-owner defect this module was changed to eliminate,
    reintroduced through another door, and strictly worse than the old behaviour
    for that input (a body id used to take the weak path). Measured
    (g-115-8496): a prose `goal_id: g-999-9` line and a fenced `goal_id: g-888-8`
    block each classified as (trace_md, <that id>) when the real citation was
    g-777-7 and the answer should have been (trace_md_weak, g-777-7).
    Do NOT "fix" this by tightening the pattern instead -- guard-1092's lesson is
    that regex over YAML is fragile; bounding WHAT it sees is the durable fix.
    """
    if not body.startswith("---"):
        return ""
    # Opening fence is line 1; find the closing fence line.
    rest = body.split("\n", 1)
    if len(rest) < 2:
        return ""
    end = re.search(r"^---[ \t]*$", rest[1], re.M)
    return rest[1][: end.start()] if end else ""

# Element keys that are batch INPUTS (identify/locate the target) rather than
# the EFFECT the batch applies. Anything outside this set is a candidate effect.
_TREE_STRUCTURAL = {
    "key", "file", "path", "line_count", "est_tokens", "depth",
    "node_type", "score", "recommended_action", "refresh_sections",
}
# At least one of these must accompany `key` for an array to be a tree batch.
_TREE_CO_FIELDS = {
    "file", "summary", "poignancy", "times_helpful", "retrieval_count",
    "line_count", "est_tokens", "recommended_action",
}


def _sh(name, *args):
    """Build an argv for a core/scripts wrapper, guard-580 / guard-581 safe.

    Never a bare ``["bash", ...]``: on win32 that argv[0] resolves through
    System32 to the WSL launcher and can hang forever. ``bash_cmd`` prepends the
    resolved interpreter and passes the script path as a POSIX string, since
    ``str(WindowsPath)`` yields backslashes that bash strips as escapes.
    """
    if SCRIPTS not in sys.path:
        sys.path.insert(0, SCRIPTS)
    from _runtime_bash import bash_cmd
    return bash_cmd(os.path.join(SCRIPTS, name), *args)


def _run(args):
    """Run a wrapper and return parsed JSON, or None on any failure."""
    try:
        p = subprocess.run(
            args, capture_output=True, text=True, timeout=TIMEOUT, cwd=REPO
        )
    except Exception:
        return None
    if p.returncode != 0:
        return None
    out = (p.stdout or "").strip()
    if not out:
        return None
    i = out.find("[")
    j = out.find("{")
    start = min(x for x in (i, j) if x >= 0) if (i >= 0 or j >= 0) else -1
    if start < 0:
        return None
    try:
        return json.loads(out[start:])
    except Exception:
        return None


def _norm(s):
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def classify(path):
    """Infer artifact type from SHAPE. Returns (type, payload)."""
    if path.endswith(".md"):
        try:
            body = open(path, encoding="utf-8", errors="replace").read(8000)
        except Exception:
            return "unreadable", None
        base = os.path.basename(path)
        if _MESSAGE_SCRATCH_RE.search(base):
            return "message_scratch", base
        # Owner resolution, strongest source first ( half 2).
        fm = _FM_GOAL_ID_RE.search(_front_matter(body))
        fn = GOAL_ID_RE.search(base)
        if fn:
            return "trace_md", fn.group(0)
        if fm:
            return "trace_md", fm.group(1)
        m = GOAL_ID_RE.search(body)
        return ("trace_md_weak", m.group(0)) if m else ("unknown_shape", None)

    try:
        d = json.load(open(path, encoding="utf-8", errors="replace"))
    except Exception:
        return "unreadable", None

    if isinstance(d, list):
        # : split the old query_capture catch-all by FIRST-ELEMENT
        # shape. Order matters:
        #   1. retrieval rows first -- a row carrying `score` (and/or `depth`)
        #      is a read projection (tree-find-node's PROJECTION, per the
        #      docstring; a retrieve.sh tree_nodes result), never an applied
        #      tree effect. A write payload never carries `score`, and a
        #      retrieval row CAN carry a tree co-field (summary), so running
        #      the tree_batch test first mis-types pure reads as unapplied
        #      work (measured: zeta relay 2026-09-30, tf-email.json -> absent).
        #   2. store snapshots: the record carries its OWN identity fields
        #      (alloc_nonce on goal records, id on asp- records) -- a read of
        #      the store, decided by identity, not by any store lookup.
        #   3. selector output: the goal-selector candidate shape.
        #   4. wm-slot captures LAST among the specific shapes: these are
        #      guard-6117's un-adjudicated class and their probe must land on
        #      `unknown` no matter what else the element happens to carry.
        #      A list-wrapped single goal PAYLOAD is routed to probe_goal
        #      (the single-record probe) instead of being swallowed here:
        #      `goal_id` is what the capture lanes carry, a payload what the
        #      filing gate carries, and a payload's landing is LOOKABLE while
        #      a capture's is not.
        if d and isinstance(d[0], dict):
            ks = set(d[0].keys())
            # 1. retrieval row: `score` WITH a tree co-field (key / file /
            #    depth) -- the read-projection shape. `score` alone must NOT
            #    fire this: a goal-selector candidate row also carries score,
            #    and its discriminator is `aspiration_id`.
            if "score" in ks and ({"key", "file", "depth"} & ks):
                return "query_capture", d
            if "alloc_nonce" in ks or (
                    "id" in ks and not ({"title", "priority",
                                         "participants"} & ks)):
                return "store_snapshot", d
            if "aspiration_id" in ks and ({"score", "breakdown", "why"} & ks):
                return "selector_output", d
            if {"observation", "sq_trigger"} <= ks or \
               {"fact", "suggested_node"} <= ks or \
               {"execution_summary", "outcome_class"} <= ks:
                return "wm_slot_capture", d
            if {"title", "priority", "participants"} <= ks:
                return "payload_list", d
            if "key" in ks and (ks & _TREE_CO_FIELDS):
                return "tree_batch", d
        if not d:
            return "empty_list", d
        return "query_capture", d

    if not isinstance(d, dict):
        return "unknown_shape", None

    ks = set(d.keys())
    # Most specific first -- a guardrail payload also carries `category`.
    if {"title", "type", "category", "content"} <= ks:
        return "reasoning_bank", d
    if "rule" in ks and ({"category", "trigger_condition"} & ks):
        return "guardrail", d
    if {"title", "priority", "participants"} <= ks:
        return "goal", d
    if "id" in ks and ({"verbatim_anchors", "content_path"} & ks):
        return "experience", d

    # ---- Extended shapes () -------------------------------------
    # APPENDED AFTER every branch above ON PURPOSE: these predicates were
    # measured ONLY against payloads that already fell through to
    # `unknown_shape`, so placing them last makes the change provably
    # non-regressive -- no payload that classifies today can be re-typed by
    # them. Populations measured on a live temp root (alpha,
    # 2026-08-24, n=463 unknown_shape dict payloads), pairwise-disjoint
    # (0 payloads matched two predicates):
    #     hypothesis 109   aspiration 44   verification 15
    #     meta_log    15   diary_entry 14  skill_gap    8
    # The last four are typed but have NO probe entry, so probe_file() returns
    # verdict="unknown" with "no probe for shape" -- naming the shape without
    # asserting anything about whether its effect landed. That is deliberate
    # per guard-3616: the fall-through must never hand a definite verdict to
    # the no-information case, and a named-but-unprobed shape is still strictly
    # more useful to a reader than `unknown_shape`.
    if {"claim", "confidence", "horizon"} <= ks:
        return "hypothesis", d
    if {"goals", "id"} <= ks and ({"initial_goal_count", "motivation"} & ks):
        return "aspiration", d
    if {"checks", "outcomes"} <= ks:
        return "verification", d
    if {"event", "insight"} <= ks and ({"procedure_match", "outcome"} & ks):
        return "meta_log", d
    if {"entry_type", "goal_id"} <= ks:
        return "diary_entry", d
    if "procedure_name" in ks and ({"encounter_log", "times_encountered"} & ks):
        return "skill_gap", d

    return "unknown_shape", None


def probe_reasoning_bank(payload):
    title = _norm(payload.get("title"))
    if not title:
        return "unknown", "payload has no title to match"
    rows = _run(_sh("reasoning-bank-read.sh", "--active"))
    if not isinstance(rows, list):
        return "unknown", "reasoning-bank-read unreadable"
    for r in rows:
        if _norm(r.get("title")) == title:
            return "encoded", "rb entry %s carries this exact title" % r.get("id")
    return "absent", "no active rb entry matches title (searched %d)" % len(rows)


def probe_guardrail(payload):
    rule = _norm(payload.get("rule"))
    if not rule:
        return "unknown", "payload has no rule to match"
    probe = rule[:120]
    rows = _run(_sh("guardrails-read.sh", "--active"))
    if not isinstance(rows, list):
        return "unknown", "guardrails-read unreadable"
    for r in rows:
        if probe and probe in _norm(r.get("rule")):
            return "encoded", "guardrail %s carries this rule text" % r.get("id")
    return "absent", "no active guardrail matches rule (searched %d)" % len(rows)


def probe_goal(payload):
    title = (payload.get("title") or "").strip()
    if not title:
        return "unknown", "payload has no title to match"
    # --title-contains is a substring filter; a long title can drift after
    # filing (reword-to-clear-duplication-gate), so match on a stable prefix.
    needle = title[:60]
    # A SHORT needle is a SUBSTRING OF EVERYTHING, and this probe's verdict can
    # authorise a delete -- so refuse to assert instead of matching loosely.
    # Measured 2026-08-30 (, bravo) as the guard-1432 negative
    # control on this classifier: the SAME payload, title truncated to the 8
    # generic chars 'Resolve ', returned encoded against  -- a
    # DIFFERENT goal than the  the untruncated payload matched. So the
    # loose branch does not merely over-match; it silently re-attributes the
    # payload to an unrelated record and still calls it consumed.
    # Non-regressive on the live population: all 24 goal-shape `encoded`
    # verdicts across 471 temp payloads carry titles of 66-303 chars (min 66),
    # so this floor changes no live verdict -- it closes the branch before a
    # short-titled payload ever reaches it. `unknown`, never `absent`: no claim
    # was established either way, and guard-3616 forbids handing a definite
    # verdict to the no-information case.
    if len(needle) < 30:
        return "unknown", (
            "title prefix %r is too short (<30 chars) to discriminate -- a "
            "substring match here can name an unrelated goal" % needle
        )
    rows = _run(
        _sh("aspirations-query.sh", "--title-contains", needle)
    )
    if not isinstance(rows, list):
        return "unknown", "aspirations-query unreadable"
    if rows:
        return "encoded", "goal %s matches title prefix" % rows[0].get("goal_id")
    return "absent", "no goal matches title prefix %r" % needle


def probe_experience(payload):
    eid = (payload.get("id") or "").strip()
    if not eid:
        return "unknown", "payload has no id to match"
    rows = _run(
        _sh("experience-read.sh", "--id", eid)
    )
    # `None` is _run's UNREADABLE signal, not an empty result: it is returned for
    # a subprocess exception, a non-zero rc, empty stdout, and a JSON parse
    # failure alike. Mapping it to `absent` would declare unapplied work during a
    # daemon outage and block the discard of every experience-shaped file --
    # violating this module's fail-open contract. Only a well-formed EMPTY result
    # is evidence of absence. (Found by fresh-eyes review of this file; the
    # sibling probe_trace_md below always had this right, and the unreadable-store
    # test covered only the reasoning_bank lane, so the divergence was invisible.)
    if rows is None:
        return "unknown", "experience-read unreadable for %s" % eid
    if isinstance(rows, list) and not rows:
        return "absent", "experience-read returned empty list for %s" % eid
    return "encoded", "experience record %s exists" % eid


def probe_trace_md(goal_id):
    rows = _run(
        _sh("experience-read.sh", "--goal", goal_id)
    )
    if rows is None:
        return "unknown", "experience-read --goal unreadable for %s" % goal_id
    if isinstance(rows, list) and not rows:
        return "absent", "no experience record references %s" % goal_id
    return "encoded", "an experience record references %s" % goal_id


def probe_message_scratch(basename):
    """Message scratch: the experience store cannot answer this question.

    The durable artifact for these shapes is a sent message (submitted PR, board
    row, outbound mail), not an experience record, so an `absent` here would be a
    definite verdict built on the wrong store. `unknown` hands the call to a
    reader instead -- the same discipline probe_goal applies to a too-short
    title, and what guard-3616 requires of the no-information case.
    """
    return "unknown", (
        "message scratch (%s): durable artifact is a sent message (PR / "
        "world/board/*.jsonl / outbound mail), not an experience record -- "
        "the experience store cannot establish this either way" % basename
    )


def probe_trace_md_weak(goal_id):
    """A body-only goal id is a citation until shown otherwise.

    Measured 4 of 4 (echo, 2026-08-21): the first goal-id-shaped token in
    the body named a goal the file merely CITED, never the owner, and all four
    files had already landed. Asking the store about a cited goal answers a
    question nobody asked, so refuse to assert rather than return `absent`.
    """
    return "unknown", (
        "goal id %s came only from the body, where it is usually a CITATION "
        "rather than the owner (4/4 measured) -- no owner resolved from "
        "filename or front matter, so no verdict is established" % goal_id
    )


def _resolve_node_path(node_file):
    """Resolve a tree-node path, honouring the external world/ and meta/ prefixes.

    Tree batches store `file` as a VIRTUAL path (`world/knowledge/tree/...`).
    `world/` is an EXTERNAL, user-configured path -- joining it to the repo root
    yields a path that never exists, so every node reads as unreadable and the
    whole lane degrades to `unknown` (measured on distill.json before this fix).
    `.claude/rules/path-resolution.md` requires routing through the configured
    resolver rather than deriving the location.
    """
    if os.path.isabs(node_file):
        return node_file
    if node_file.startswith(("world/", "meta/")):
        try:
            if SCRIPTS not in sys.path:
                sys.path.insert(0, SCRIPTS)
            from _paths import resolve_file_path
            return str(resolve_file_path(node_file))
        except Exception:
            return None
    return os.path.join(REPO, node_file)


def _read_front_matter(node_file):
    """Parse a tree node's own front matter. Never the tree-find-node projection."""
    p = _resolve_node_path(node_file)
    if not p or not os.path.exists(p):
        return None
    try:
        text = open(p, encoding="utf-8", errors="replace").read(20000)
    except Exception:
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    fm = {}
    for line in text[3:end].splitlines():
        if ":" in line and not line.lstrip().startswith("#"):
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip()
    return fm


_MIN_FIELD_VOCAB = 5
_VOCAB_CACHE = {}


def _tree_fm_vocabulary():
    """Count how many tree nodes actually USE each front-matter key.

    A batch key that merely shares a name with something is not an observable
    effect. Measured 2026-08-01 over 1309 nodes carrying front matter:
    `poignancy` appears on 55, while `utility_ratio`, `times_helpful` and
    `retrieval_count` appear on exactly 1 each. A boolean "is this a real key"
    test passes all four; only a THRESHOLD separates a field the tree genuinely
    carries from one that occurs once. The gap 1 -> 55 is why the cutoff is 5.

    This matters because it decides a FALSE ABSENT. `distill.json` is a
    distillation RECOMMENDATION whose retrieval_count/times_helpful/utility_ratio
    are telemetry INPUTS, never written into a node -- so "field absent on every
    target" means the probe cannot see this effect, not that the work is
    unapplied. Reporting `absent` there would block that discard forever.
    """
    if _VOCAB_CACHE:
        return _VOCAB_CACHE
    import collections
    import glob
    try:
        if SCRIPTS not in sys.path:
            sys.path.insert(0, SCRIPTS)
        from _paths import WORLD_DIR
        root = os.path.join(str(WORLD_DIR), "knowledge", "tree")
    except Exception:
        return _VOCAB_CACHE
    counts = collections.Counter()
    for p in glob.glob(os.path.join(root, "**", "*.md"), recursive=True):
        try:
            t = open(p, encoding="utf-8", errors="replace").read(3000)
        except Exception:
            continue
        if not t.startswith("---"):
            continue
        e = t.find("\n---", 3)
        if e < 0:
            continue
        for line in t[3:e].splitlines():
            if ":" in line and not line.startswith((" ", "\t", "#")):
                counts[line.split(":", 1)[0].strip()] += 1
    _VOCAB_CACHE.update(counts)
    return _VOCAB_CACHE


def probe_tree_batch(rows):
    """Probe the FIELD the batch applies, on the batch's own target nodes."""
    if not rows:
        return "unknown", "empty batch"
    candidates = [
        k for k in rows[0].keys()
        if k not in _TREE_STRUCTURAL and not isinstance(rows[0].get(k), (dict, list))
    ]
    if not candidates:
        return "unknown", "no candidate effect field outside the structural set"
    vocab = _tree_fm_vocabulary()
    effect_fields = [k for k in candidates if vocab.get(k, 0) >= _MIN_FIELD_VOCAB]
    if not effect_fields:
        return "unknown", (
            "no candidate field %s is an established tree front-matter key "
            "(<%d nodes use it) -- this batch's effect is not observable in "
            "front matter" % (candidates[:4], _MIN_FIELD_VOCAB)
        )
    checked = applied = 0
    for el in rows[:5]:
        nf = el.get("file")
        if not nf:
            continue
        fm = _read_front_matter(nf)
        if fm is None:
            continue
        checked += 1
        if any(f in fm and fm[f] not in ("", "null", "None") for f in effect_fields):
            applied += 1
    if checked == 0:
        return "unknown", "no target node front matter was readable"
    if applied == checked:
        return "encoded", "effect field(s) %s present on %d/%d sampled nodes" % (
            effect_fields[:3], applied, checked)
    if applied == 0:
        return "absent", "effect field(s) %s absent on all %d sampled nodes" % (
            effect_fields[:3], checked)
    return "unknown", "effect field(s) present on %d of %d sampled nodes (partial)" % (
        applied, checked)


def probe_hypothesis(payload):
    """Pipeline record. `pipeline-read.sh --id` exits 0 for BOTH hit and miss,
    so the exit code discriminates nothing -- the `error` key does. Only a
    well-formed `not_found` is evidence of absence; every OTHER error shape is
    a store we could not read, which must stay `unknown` per this module's
    fail-open contract (docstring, and guard-3616)."""
    hid = (payload.get("id") or "").strip()
    if not hid:
        return "unknown", "payload has no id to match"
    rec = _run(_sh("pipeline-read.sh", "--id", hid))
    if rec is None:
        return "unknown", "pipeline-read unreadable for %s" % hid
    if isinstance(rec, dict) and rec.get("error"):
        if rec.get("error") == "not_found":
            return "absent", "no pipeline record %s" % hid
        return "unknown", "pipeline-read error %r for %s" % (rec.get("error"), hid)
    return "encoded", "pipeline record %s exists" % hid


def probe_aspiration(payload):
    """Aspiration record. Same error-key discrimination as probe_hypothesis."""
    aid = (payload.get("id") or "").strip()
    if not aid:
        return "unknown", "payload has no id to match"
    rec = _run(_sh("aspirations-read.sh", "--source", "world", "--id", aid))
    if rec is None:
        return "unknown", "aspirations-read unreadable for %s" % aid
    if isinstance(rec, dict) and rec.get("error"):
        if rec.get("error") in ("not_found", "no_match"):
            return "absent", "no aspiration record %s" % aid
        return "unknown", "aspirations-read error %r for %s" % (rec.get("error"), aid)
    if isinstance(rec, list) and not rec:
        return "absent", "aspirations-read returned empty list for %s" % aid
    return "encoded", "aspiration record %s exists" % aid


def probe_store_snapshot(rows):
    """A store RECORD dump: the durable record is the store itself.

    g-115-10961. By construction this is a read of the store -- goal records
    carrying alloc_nonce, asp- records -- so it carries nothing the store
    plus .history does not (the 376-file, byte-head population behind
    guard-5579). NO store lookup is performed and none is claimed: `derived`
    is positive (discard safe by identity) but non-asserting (no effect was
    checked), the exact split guard-6117 demands.
    """
    return "derived", (
        "store-record dump (%d record(s) with store identity fields) -- "
        "the store is the durable record; the dump carries nothing the "
        "store plus .history does not" % (len(rows) if isinstance(rows, list) else 0)
    )


def probe_selector_output(rows):
    """A goal-selector candidate dump: a re-derivable QUERY over the store."""
    return "derived", (
        "goal-selector candidate list (%d row(s)) -- re-derivable from the "
        "queue by re-running the selector; no state of its own"
        % (len(rows) if isinstance(rows, list) else 0)
    )


def probe_empty_list(_rows):
    """An empty list holds no effect to look for and nothing to keep."""
    return "derived", "empty list -- no payload, no effect"


def probe_wm_slot_capture(rows):
    """Working-memory slot capture: guard-6117's un-adjudicated class.

    These entries (spark_capture observation/sq_trigger, encoding_capture
    fact/suggested_node, exp_capture execution_summary) are the reducer's
    input at generalize-down. NOTHING about whether they were ADJUDICATED is
    observable from their shape or any store, so this probe asserts nothing
    -- `unknown`, by identity, with no failure path. It never returns
    encoded or derived, so a shape-based discard of un-adjudicated captures
    is structurally impossible (the class the g-001-395 incident saved).
    """
    n = len(rows) if isinstance(rows, list) else 0
    return "unknown", (
        "working-memory slot capture (%d entry(ies)) -- un-adjudicated "
        "capture content (guard-6117): shape alone can never clear it; "
        "a reader must decide" % n
    )


def probe_payload_list(rows):
    """A list-wrapped goal PAYLOAD: route each element through the single-
    record goal probe. g-115-10961: this is the class that used to bypass
    probe_goal's existence check entirely -- a one-element list of a
    goal-shaped payload (g-326-854.json) skipped the single-record lane
    because classify only knew lists or dicts.

    The verdict is the WEAKEST element verdict: one unlanded payload in the
    list keeps the doc from being cleared. Fail-open preserved: an
    unreadable element store yields `unknown`, never `absent`.
    """
    if not isinstance(rows, list) or not rows:
        return "unknown", "no payload element to route"
    verdicts = []
    for el in rows[:5]:
        if isinstance(el, dict):
            v, e = probe_goal(el)
        else:
            v, e = "unknown", "element is not a dict"
        verdicts.append((v, e))
    if any(v == "absent" for v, _ in verdicts):
        v, e = verdicts[0]
        first_el = rows[0] if isinstance(rows[0], dict) else {}
        return "absent", "element goal %s unlanded: %s" % (
            first_el.get("title", "?")[:40], e)
    if any(v == "encoded" for v, _ in verdicts):
        v, e = verdicts[0]
        return "encoded", "element verdict %s (%d element(s) checked)" % (
            e, len(verdicts))
    return "unknown", "no element verdict established: %s" % verdicts[0][1]


_PROBES = {
    "reasoning_bank": probe_reasoning_bank,
    "guardrail": probe_guardrail,
    "goal": probe_goal,
    "experience": probe_experience,
    "tree_batch": probe_tree_batch,
    "trace_md": probe_trace_md,
    "trace_md_weak": probe_trace_md_weak,
    "message_scratch": probe_message_scratch,
    "hypothesis": probe_hypothesis,
    "aspiration": probe_aspiration,
    #  list sub-shapes
    "store_snapshot": probe_store_snapshot,
    "selector_output": probe_selector_output,
    "empty_list": probe_empty_list,
    "wm_slot_capture": probe_wm_slot_capture,
    "payload_list": probe_payload_list,
}


def probe_file(path):
    result = {"file": path, "artifact_type": None, "verdict": "unknown", "evidence": ""}
    if not os.path.exists(path):
        result["evidence"] = "file does not exist"
        return result
    try:
        atype, payload = classify(path)
        result["artifact_type"] = atype
        fn = _PROBES.get(atype)
        if fn is None:
            result["evidence"] = "no probe for shape %r -- LLM judgement" % atype
            return result
        verdict, evidence = fn(payload)
        result["verdict"] = verdict
        result["evidence"] = evidence
    except Exception as e:  # fail-open: never emit `absent` from a bug
        result["verdict"] = "unknown"
        result["evidence"] = "probe error (fail-open): %s: %s" % (type(e).__name__, e)
    return result


def main():
    ap = argparse.ArgumentParser(
        description="Probe whether a temp artifact's effect already landed in its store."
    )
    ap.add_argument("files", nargs="+", help="temp file path(s) to probe")
    ap.add_argument("--json", action="store_true", help="emit JSON")
    args = ap.parse_args()

    results = [probe_file(f) for f in args.files]
    if args.json:
        print(json.dumps(results if len(results) > 1 else results[0], indent=2))
    else:
        for r in results:
            print("%-9s %-15s %s  -- %s" % (
                r["verdict"], r["artifact_type"], os.path.basename(r["file"]),
                r["evidence"]))
    # Exit 0 always: this is advisory. The caller reads the verdict, not the rc.
    return 0


if __name__ == "__main__":
    sys.exit(main())
