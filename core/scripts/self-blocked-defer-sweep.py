#!/usr/bin/env python3
"""Measure the SELF-BLOCKED share of the deferred-goal queue — read-only.

WHAT A SELF-BLOCKED DEFER IS: a `precondition_unmet:` whose named precondition
is the goal's OWN unfinished deliverable. `precondition_unmet:` re-probes BY
DESIGN, so the framework re-asks "is it true yet?" on a cadence — and for this
class the answer is NO forever, because nothing outside the goal is making it
true. The goal waits on itself, at a 120h fail-open TTL, indefinitely.

WHY reclaim-routed-work.md's TWO AXES BOTH MISS IT. The PREMISE axis re-probes
and finds the condition still true (it is). The RULE axis asks whether a grant
or convention retired the excuse (none did). Both correctly return "still
blocked" and the goal freezes anyway. This is a THIRD axis — is the precondition
EXOGENOUS to the goal, or IS it the goal? (Origin: g-363-19 -> g-363-59.)

═══ WHY THE PREDICATE IS A NEGATIVE FILTER, MEASURED BOTH WAYS ═══

The obvious predicate — diff the defer's named precondition against the goal's
own remaining-work text — was measured and REJECTED before this script existed:

  * TITLE-vs-DEFER token overlap admits almost everything. 87 of 153
    `precondition_unmet:` rows (56.9%) share >=2 distinctive tokens, and reading
    the top 14 verbatim, ZERO were self-blocked — they were locus blocks,
    dependency waits and time windows. A well-written defer NATURALLY restates
    its own goal's subject; that is what makes it readable. Same perverse
    gradient as guard-3882 and as locus-sweep.py's provenance false-positives:
    the better the defer is documented, the more it looks like the target.
  * The "remaining-work list" is PROSE inside progress_note, and the SSOT
    population does not even carry that field. A prose-vs-prose diff driving a
    write REFUSAL would refuse legitimate defers on a fuzzy match.

So the predicate inverts: ask WHO CLEARS THIS. A defer is exogenous when it
names a party other than "whoever picks up this goal" — a box, another goal, a
date, an accumulation count, live traffic, a human, a role. A defer that names
NO external clearer is the candidate. Over-excluding is deliberate: it drives
the count toward a FLOOR, and a floor is what this question needs.

READ-ONLY BY CONSTRUCTION: opens nothing for writing, imports no mutation
helper, has no --apply. Same posture as locus-sweep.py and the scar-tissue
cadence — a sweep that proposes, never acts.

IT REPORTS CANDIDATES; IT DOES NOT RENDER A VERDICT (guard-4432). A band is a
statement about what the text NAMES, never a conclusion that a goal is blocked
on itself, and this script deliberately attaches no action instruction to any
row. Adjudication is a reader's job.

═══ THE BAND COUNTS ARE EXCLUSION COUNTS, NOT A TAXONOMY ═══

Read this before quoting a band size as a finding. `classify` walks CLEARERS in
order and returns the FIRST family that matches, so a row naming two clearers is
attributed to whichever family is listed earlier — the cascade is tuned to
EXCLUDE reliably, not to attribute correctly. Every non-candidate band is
therefore a lower bound on itself and an upper bound on nothing.

MEASURED (g-363-60, 2026-08-20). Role-classifying all 33 `other-goal`
rows by opening them: only 5 were genuine goal-waits (4 could adopt `blocked_by`,
1 already had), 1 named a goal absent from every store, 5 cited their OWN id,
and 11 were locus / date / accumulation / role blocks that merely CITED a goal
id in passing. So `other-goal: 33` overstates "waiting on another goal" by ~6x.
This is guard-3154 exactly — an id occurring in a field has a ROLE, and the
citation share does not average out.

The worked example is one word wide: four live-PLAY-session blocks read "no
Linux fleet box can host one", and the locus pattern was `\blinux box\b`, which
"Linux fleet box" does not match — so four locus rows fell through to
`other-goal`. The pattern now tolerates one intervening qualifier. Fixing it
moved rows BETWEEN exclusion families and left the candidate floor unchanged,
which is the whole point: the floor is what this instrument is for, and the band
attribution around it is soft.

Do NOT respond to this by chasing regex precision. A first-match cascade over
free prose will always mis-attribute some rows, the failure is invisible in the
output (a wrongly-excluded row never appears), and the candidate count — the one
number this script exists to produce — is invariant under every such fix. The
correct response is to open the rows before quoting a band, which is what the
paragraph above did.

═══ THE NAMED-CLEARER REPORT (g-115-13453, finding [4] of g-115-10258) ═══

The other-goal band above is an EXCLUSION: it keeps a row out of the candidate
count and then drops it. Every such row carries a cheap, mechanical question
nothing asked: IS THE GOAL ITS DEFER NAMES NOW TERMINAL, OR HAS THAT GOAL'S RECORD
CHANGED SINCE THE DEFER WAS WRITTEN? Motivating case: a defer reading "Clears when
g-373-109 lands ..." stayed in force after g-373-109 landed exactly that and said so
on its own record. A deferred goal never surfaces to be read, so nothing joined the
two.

`named_goal_clearers` asks it of EVERY deferred row, whatever its prefix, whose text
names a goal id. The id grammar is goal_id_patterns', the one the other-goal family
uses. Each named id is looked up in every queue store: live, archive, and the
eviction census, where an aged terminal goal survives ONLY as a bare id. A row is
REPORTED when a named goal is terminal, or its `last_modified` is later than the
row's `defer_reason_set_at`. It reports and never acts: no defer is cleared or
edited, and the clearing condition is NOT parsed (the prose-vs-prose diff measured
and rejected above).

What a reported row does NOT establish. A named id has a ROLE the report cannot read
(the clearer, a sibling, a handoff pointer, provenance), so a reported row is a row
to OPEN, never a stale defer. `changed_since_defer` is the weak signal: any claim,
release or note moves a live goal's `last_modified`, so it fires on goals that are
merely being worked. An evicted goal has no timestamp (the census is an id set), so
it can be terminal and never "changed". An id the index cannot resolve
(`unresolved`) or finds in more than one queue (`ambiguous`) is COUNTED, never read
as clean. A row citing only its own id is dropped.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402
from _goal_census import census_evicted_ids  # noqa: E402
# ONE owner of the goal-id grammar (): the other-goal family below and
# named_goal_ids() both read it, so the band and the report cannot disagree.
from goal_id_patterns import GOAL_ID_ANYWHERE, GOAL_ID_EMBEDDED  # noqa: E402


def _audit_module():
    """audit-deferred-defers, imported afresh (hyphenated filename, hence importlib).

    Fresh on every call, never cached: the module binds `_paths.WORLD_DIR` and
    `agents_root` when it executes, so a caller that re-points `_paths` (the tests)
    must get a module that sees it. Same import locus-sweep.py uses.
    """
    path = SCRIPT_DIR / "audit-deferred-defers.py"
    spec = importlib.util.spec_from_file_location("_audit_deferred_defers", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_population():
    """Reuse audit-deferred-defers.load_deferred_with_coverage() — do NOT
    re-derive it. Returns (rows, coverage).

    That function owns the population definition (world + every agent
    aspirations.jsonl, non-null defer_reason, TERMINAL_STATUSES excluded) and
    routes through _paths. A second definition here would drift from it
    silently, and the two counts would disagree with nothing to say which was
    right.

    Coverage is what lets main() tell an unreadable queue from an empty one;
    `rows` alone cannot, because both are [].
    """
    return _audit_module().load_deferred_with_coverage()


# ── the external-clearer families ───────────────────────────────────────────
#
# EVERY TOKEN IS \b-ANCHORED (guard-3845). An unanchored fragment matches inside
# unrelated words and the dominant false-positive is invisible in the output,
# because a wrongly-EXCLUDED row simply never appears.
#
# ROLE is listed separately rather than folded into the exogenous families: a
# "reducer-only" block is exogenous to a WORKER and not to the fleet, so it
# clears when a differently-roled Body picks the goal up. Collapsing it into
# either neighbouring band would erase that distinction (guard-2418's shape —
# two paths that take the same action today must still stay separable).
CLEARERS = (
    ("locus", r"\bcc-\d+\b|\bLAPTOP-[A-Z0-9-]+|\bDESKTOP-[A-Z0-9-]+"
              r"|\b\w+_required\b|\bhost-bound\b|\bbox-bounded\b|\bthis box\b"
              r"|\bowning box\b|\bthe \w+ host\b"
              # one optional intervening qualifier: "linux box" AND "Linux
              # fleet box". The bare two-word form missed four real locus rows
              # (/199/201/204, "no Linux fleet box can host one"),
              # which then fell through to `other-goal` — see the band-counts
              # note in the module docstring.
              r"|\b(?:windows|linux)\s+(?:\w+\s+)?box\b"),
    # The goal-id alternative IS goal_id_patterns.GOAL_ID_ANYWHERE, not a copy of it:
    # named_goal_ids() reads the same grammar, so "this row names a goal" means one
    # thing in the band and in the named-clearer report ().
    ("other-goal", GOAL_ID_ANYWHERE.pattern
                   + r"|\bblocked_on_dependency\b|\bdepends on\b"
                   r"|\bPR\b|\b#\d+\b|\bmerged\b|\breview\b"),
    ("date-or-window", r"\b20\d\d-\d\d-\d\d\b|\bdate gate\b|\bdays?\b|\bweeks?\b"
                       r"|\bhours?\b|\bresolves_by\b|\bearliest_wake\w*\b|\bwindow\b"
                       r"|\bquiesced?\b|\bcadence\b"),
    ("accumulation", r"\b\d+\s*(?:of|/)\s*(?:the\s+)?(?:required\s+)?\d+\b"
                     r"|\baccumulated?\b|\bsamples?\b|\bqualifying\b|\bdenominator\b"
                     r"|\bnot occurred\b|\bhas not\b|\bhave not\b|\bthreshold\b"),
    ("live-signal", r"\blive\b|\btraffic\b|\bdeploy\w*\b|\bcold ?start\w*\b"
                    r"|\bsession\b|\bproduction\b|\bcustomer\b|\bE2E\b"),
    ("human", r"\bapprov\w*\b|\bowner\b|\buser\b|\bcounsel\b|\bcredentials?\b"
              r"|\bpermissions?\b|\backnowledg\w*\b|\bomni\b"),
    ("role", r"\breducer[- ]only\b|\bworker cannot\b|\bneeds reducer\b"
             r"|\breducer to run\b|\bPhase 3\.6[0-9]?\b"),
)
COMPILED = tuple((name, re.compile(pat, re.I)) for name, pat in CLEARERS)

_PREFIX = "precondition_unmet"


def classify(defer_reason: str) -> str:
    """Which band does this defer_reason fall in?

    Returns one of:
      out_of_scope            not a `precondition_unmet:` defer at all
      exogenous:<family>      names an external clearer (see CLEARERS)
      role                    clears when a differently-roled Body picks it up
      self_blocked_candidate  names NO external clearer

    `self_blocked_candidate` is a statement about what the TEXT NAMES. It is not
    a finding that the goal is blocked on itself — that requires reading the
    goal (guard-4432).
    """
    text = str(defer_reason or "")
    if not text.strip().lower().startswith(_PREFIX):
        return "out_of_scope"
    for name, rx in COMPILED:
        if rx.search(text):
            return "role" if name == "role" else f"exogenous:{name}"
    return "self_blocked_candidate"


# ── controls (guard-3845: POSITIVE **and** NEGATIVE, in the same call) ───────
#
# guard-4512: a control that certifies the INPUT cannot certify the QUESTION. A
# population-size assertion would prove only that the loader ran. These fixtures
# exercise `classify` itself, and every string is a VERBATIM excerpt from the
# live corpus rather than an invented one, so the control tests shapes
# production actually contains (guard-920).
#
# The NEGATIVE half is the load-bearing one here: this predicate's failure mode
# is UNDER-exclusion (an exogenous row surfacing as a candidate), and a
# positive-only control cannot see it.
CONTROL = (
    # POSITIVE — must reach self_blocked_candidate
    ("precondition_unmet: candidate fix (b) implementation needed "
     "(candidate (c) refuted)",
     "self_blocked_candidate", "the precondition is the goal's own fix"),
    ("precondition_unmet: two verification outcomes remain unmet -- (1) count "
     "tree nodes carrying ready_to_decompose; (2) decide whether "
     "decompose_threshold in tree.yaml retains a consumer",
     "self_blocked_candidate", "names the goal's OWN verification outcomes"),
    ("precondition_unmet: code change implementing option (b) execute=False "
     "threading and associated tests not yet written",
     "self_blocked_candidate", "unwritten code is not an external party"),
    # NEGATIVE — must NOT reach self_blocked_candidate
    ("precondition_unmet:studio_session_required — RE-PROBED 2026-08-15T20:00 "
     "(foxtrot, laptop-host, the Studio host).",
     "exogenous:locus", "a declared locus clears on another box"),
    ("precondition_unmet: g-350-215 (HIGH, intended_agent foxtrot, status "
     "pending) — provision the DEV-place host infra",
     "exogenous:other-goal", "another goal is the clearer"),
    ("precondition_unmet: 0 of the required 8 qualifying closes have "
     "accumulated, measured 2026-08-10 on the owning box",
     "exogenous:locus", "locus matches first; still correctly exogenous"),
    ("precondition_unmet: hypothesis resolution is reducer-only (worker Phase "
     "3.65); evidence captured in outcome_note",
     "role", "clears when a reducer picks it up, not when the world changes"),
    ("human_blocked: owner must authorize the production deploy",
     "out_of_scope", "a different prefix — never auto-clears by design"),
)


def run_control():
    """Return (ok, failures). Never mutates anything."""
    bad = []
    for text, want, why in CONTROL:
        got = classify(text)
        if got != want:
            bad.append({"expected": want, "got": got, "why": why,
                        "text": text[:110]})
    return (not bad), bad


# ── the named-clearer report () ───────────────────────────────────

_DISPOSITION_RANK = {"live": 0, "archived": 1, "evicted": 2}


def named_goal_ids(defer_reason) -> list:
    """The goal ids a defer_reason names, first appearance first, each once.

    Same grammar as the other-goal family's goal-id alternative (both read
    goal_id_patterns), so a row has a named id exactly when that alternative
    matches it. The one difference: a decomposition child keeps its `-a` suffix,
    so "g-115-12-a" names the child and not its parent. Nothing else is read from
    the text: no verb ("lands", "completes") and no clearing condition is parsed.
    """
    out: list = []
    for m in GOAL_ID_EMBEDDED.finditer(str(defer_reason or "")):
        if m.group(0) not in out:
            out.append(m.group(0))
    return out


def _goal_stores(audit) -> list:
    """[(label, live_path, archive_path)]: the world queue, then every agent queue.

    The SAME enumeration the population loader walks (`audit` is that module), so a
    deferred goal always sits inside the stores its named goals are looked up in.
    Agent queues are labelled by agent name: agent-queue goal ids repeat across
    agents (g-115-8567), so an id found in two stores is reported as ambiguous,
    never resolved by a guess.
    """
    out = []
    if audit.WORLD_DIR.is_dir():
        out.append(("world", audit.WORLD_DIR / "aspirations.jsonl",
                    audit.WORLD_DIR / "aspirations-archive.jsonl"))
    for name, live in audit._enumerate_agents():
        out.append((name, live, live.with_name("aspirations-archive.jsonl")))
    return out


def index_named_goals(stores, wanted) -> tuple:
    """Look the ids in `wanted` up in every store -> (index, coverage).

    index = {goal_id: [candidate]}, ONE candidate per store that knows the id:
    {store, disposition, status, last_modified, asp_id}. Inside a store the best
    disposition wins: a live record is current, an archive row may be an older
    snapshot of it, and the eviction census holds no record at all, only the id and
    the status it ended in. An aged terminal goal survives nowhere else, and a
    lookup that stops at the records reads it as never having existed (g-353-108).
    The census carries no timestamp, so an evicted candidate has `last_modified`
    None.

    coverage = {stores_read, goals_scanned, parse_skipped}: what the read actually
    saw, so a caller can tell an unresolved id from a read that saw nothing
    (guard-4093).
    """
    index: dict = {}
    cov = {"stores_read": 0, "goals_scanned": 0, "parse_skipped": 0}
    if not wanted:
        return index, cov
    for label, live, archive in stores:
        best: dict = {}

        def keep(gid, cand):
            old = best.get(gid)
            if old is None or (_DISPOSITION_RANK[cand["disposition"]]
                               < _DISPOSITION_RANK[old["disposition"]]):
                best[gid] = cand

        for path, disposition in ((live, "live"), (archive, "archived")):
            if disposition == "archived":
                # The eager pull never re-pulls an archive, so a stale or store-only
                # copy would turn an archived goal into an unresolved id ().
                from _fresh_read import refresh_for_read
                refresh_for_read(path, label="self-blocked-defer-sweep")
            if not path.is_file():
                continue
            cov["stores_read"] += 1
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    asp = json.loads(line)
                except json.JSONDecodeError:
                    cov["parse_skipped"] += 1
                    continue
                if not isinstance(asp, dict):
                    continue
                for g in asp.get("goals") or []:
                    if not isinstance(g, dict):
                        continue
                    cov["goals_scanned"] += 1
                    gid = g.get("id")
                    if isinstance(gid, str) and gid in wanted:
                        keep(gid, {"disposition": disposition,
                                   "status": g.get("status"),
                                   "last_modified": g.get("last_modified"),
                                   "asp_id": asp.get("id")})
                for status, ids in census_evicted_ids(asp).items():
                    for gid in wanted.intersection(ids):
                        keep(gid, {"disposition": "evicted", "status": status,
                                   "last_modified": None, "asp_id": asp.get("id")})
        for gid, cand in best.items():
            index.setdefault(gid, []).append(dict(cand, store=label))
    return index, cov


def judge_named(cand, defer_set_at, terminal) -> str:
    """One resolved named goal, judged against ONE defer.

    `terminal`             the goal ended (its status is in `terminal`)
    `changed_since_defer`  not terminal, and its last_modified is later than the
                            defer's set time: the weak signal
    `unchanged`            not terminal, last modified at or before the defer
    `undated`              a timestamp needed to compare is absent or unreadable;
                            counted, never read as unchanged
    """
    if str(cand.get("status") or "").strip().lower() in terminal:
        return "terminal"
    set_at = parse_naive_iso(defer_set_at)
    changed = parse_naive_iso(cand.get("last_modified"))
    if set_at is None or changed is None:
        return "undated"
    return "changed_since_defer" if changed > set_at else "unchanged"


def named_goal_clearers(pop, stores, terminal) -> tuple:
    """For each deferred row that names a goal: is that goal terminal, or changed
    since the defer was written? -> (report, own_ids_unseen). Reads only.

    CONTROL (guard-4512: a control that certifies the INPUT cannot certify the
    QUESTION, so this one runs the lookup itself): each deferred row's OWN goal is
    looked up through the same index and must be found in its own store. A row that
    is not found means the stores were enumerated or read differently from the
    population, and every `unresolved` below would be an artefact of that, so the
    caller refuses (`own_ids_unseen` non-empty) instead of reporting.
    """
    pairs = []              # (row, [named ids other than the row's own])
    self_cites = 0
    for g in pop:
        ids = []
        for gid in named_goal_ids(g.get("defer_reason")):
            if gid == g.get("goal_id"):
                self_cites += 1
            else:
                ids.append(gid)
        if ids:
            pairs.append((g, ids))
    named_ids = {gid for _g, ids in pairs for gid in ids}
    own = {("world" if g.get("src") == "world" else str(g.get("agent")), g["goal_id"])
           for g in pop if g.get("goal_id")}
    index, cov = index_named_goals(stores, named_ids | {gid for _l, gid in own})
    unseen = sorted((lab, gid) for lab, gid in own
                    if not any(c["store"] == lab for c in index.get(gid, ())))

    verdicts = {k: 0 for k in ("terminal", "changed_since_defer", "unchanged",
                               "undated", "unresolved", "ambiguous")}
    terminal_by_status: dict = {}
    ranked = []
    for g, ids in pairs:
        named = []
        for gid in ids:
            cands = index.get(gid, [])
            if len(cands) == 1:
                c = cands[0]
                verdict = judge_named(c, g.get("defer_set_at"), terminal)
                n = {"id": gid, "verdict": verdict, "store": c["store"],
                     "disposition": c["disposition"], "status": c["status"],
                     "last_modified": c["last_modified"]}
                if verdict == "terminal":
                    st = str(c["status"]).strip().lower()
                    terminal_by_status[st] = terminal_by_status.get(st, 0) + 1
            else:
                verdict = "ambiguous" if cands else "unresolved"
                n = {"id": gid, "verdict": verdict,
                     "stores": sorted(c["store"] for c in cands)}
            verdicts[verdict] += 1
            named.append(n)
        if any(n["verdict"] in ("terminal", "changed_since_defer") for n in named):
            # completed named goal first (the motivating case), any other terminal
            # second, the weak changed_since_defer last; oldest defer first within a tier
            tier = min([0 if str(n["status"]).strip().lower() == "completed" else 1
                        for n in named if n["verdict"] == "terminal"] or [2])
            ranked.append((tier, g.get("defer_set_at") or "~", g.get("goal_id") or "", {
                "goal_id": g.get("goal_id"), "src": g.get("src"),
                "agent": g.get("agent"), "asp_id": g.get("asp_id"),
                "status": g.get("status"), "title": g.get("title"),
                "defer_set_at": g.get("defer_set_at"),
                "defer_reason": g.get("defer_reason"), "named": named}))
    ranked.sort(key=lambda t: t[:3])
    return {
        "rows_naming_a_goal": len(pairs),
        "of_which_precondition_unmet": sum(
            1 for g, _ids in pairs if classify(g.get("defer_reason")) != "out_of_scope"),
        "named_ids_distinct": len(named_ids),
        "self_citations_dropped": self_cites,
        "verdicts": verdicts,
        "terminal_by_status": dict(sorted(terminal_by_status.items())),
        "rows_reported": len(ranked),
        "index_coverage": dict(cov, own_ids_checked=len(own)),
        "reported": [t[3] for t in ranked],
    }, unseen


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Read-only: measure the self-blocked share of the deferred "
                    "queue. Reports candidates for adjudication; renders no "
                    "verdict and prescribes no action.")
    ap.add_argument("--json", action="store_true",
                    help="emit the full result as JSON instead of a report")
    ap.add_argument("--limit", type=int, default=0,
                    help="print at most N candidate rows and N named-clearer "
                         "rows (0 = all)")
    args = ap.parse_args(argv)

    ok, bad = run_control()
    if not ok:
        print("CONTROL REGRESSED — the classifier is broken, so an empty band "
              "would mean nothing. Refusing to report.", file=sys.stderr)
        for b in bad:
            print(f"  expected={b['expected']} got={b['got']} :: {b['why']}\n"
                  f"    {b['text']}", file=sys.stderr)
        return 2

    pop, cov = _load_population()
    if not cov["goals_scanned"]:
        print("REFUSING: the SSOT loader scanned ZERO goals across "
              f"{cov['sources_read']} queue file(s). That is an unreadable or "
              "truncated queue, NOT a queue with no self-blocked defers. (A "
              "queue that was read and holds goals, none of them deferred, is "
              "a clean empty census and is reported as one.)", file=sys.stderr)
        return 2

    audit = _audit_module()
    named, unseen = named_goal_clearers(pop, _goal_stores(audit), audit.TERMINAL_STATUSES)
    if unseen:
        print("REFUSING: the named-goal index could not find "
              f"{len(unseen)} of the deferred rows' OWN goals in their own queue "
              "store, so every id it would report as unresolved is an artefact of "
              "how the stores were read, not a finding. First few (store, goal): "
              f"{unseen[:5]}", file=sys.stderr)
        return 2

    bands: dict[str, list] = {}
    for g in pop:
        bands.setdefault(classify(g.get("defer_reason")), []).append(g)

    cands = bands.get("self_blocked_candidate", [])
    in_scope = [g for g in pop
                if str(g.get("defer_reason") or "").strip().lower()
                .startswith(_PREFIX)]

    if args.json:
        print(json.dumps({
            "population": len(pop),
            "coverage": cov,
            "in_scope_precondition_unmet": len(in_scope),
            "band_counts": {k: len(v) for k, v in sorted(bands.items())},
            "self_blocked_candidates": [
                {"goal_id": g.get("goal_id"), "src": g.get("src"),
                 "asp_id": g.get("asp_id"), "status": g.get("status"),
                 "defer_set_at": g.get("defer_set_at"),
                 "title": g.get("title"), "defer_reason": g.get("defer_reason")}
                for g in cands],
            "named_goal_clearers": named,
        }, indent=2))
        return 0

    print(f"deferred population (SSOT loader) : {len(pop)}")
    print(f"scanned (queue files / goals)     : {cov['sources_read']} / "
          f"{cov['goals_scanned']}")
    print(f"in scope (precondition_unmet:)    : {len(in_scope)}")
    print()
    for band, rows in sorted(bands.items(), key=lambda x: -len(x[1])):
        print(f"  {len(rows):4d}  {band}")
    print("  ^ EXCLUSION counts, NOT a taxonomy: first-match-wins over an "
          "ordered cascade, so a row\n    naming two clearers lands in "
          "whichever family is listed first. Measured, the `other-goal`\n"
          "    band overstated real goal-waits ~6x. Open the rows before "
          "quoting a band size.")
    pct = (100.0 * len(cands) / len(in_scope)) if in_scope else 0.0
    print(f"\nSELF-BLOCKED CANDIDATES: {len(cands)} of {len(in_scope)} "
          f"in-scope ({pct:.1f}%)")
    print("Each row NAMES no external clearer. Whether the precondition is the "
          "goal's own deliverable is a reader's call — open the goal.\n")

    rows = cands[: args.limit] if args.limit else cands
    for g in rows:
        print(f"--- {g.get('goal_id')}  [{g.get('src')}]  "
              f"status={g.get('status')}  deferred={g.get('defer_set_at')}")
        print(f"    TITLE : {str(g.get('title'))[:150]}")
        print(f"    DEFER : {str(g.get('defer_reason'))[:280]}")
    if args.limit and len(cands) > args.limit:
        print(f"\n({len(cands) - args.limit} further candidate(s) not printed "
              f"— --limit {args.limit} was in effect. NOT a clean tail.)")

    print()
    print("NAMED-CLEARER REPORT: a defer that names a goal — is that goal done, or "
          "changed since the defer?")
    print(f"  deferred rows naming a goal     : {named['rows_naming_a_goal']} "
          f"(precondition_unmet: {named['of_which_precondition_unmet']}; own-id "
          f"citations dropped: {named['self_citations_dropped']})")
    ic = named["index_coverage"]
    print(f"  index read (stores / goals)     : {ic['stores_read']} / "
          f"{ic['goals_scanned']}  (unparseable lines: {ic['parse_skipped']}; all "
          f"{ic['own_ids_checked']} deferred rows' own goals were found)")
    print("  per (row, named id) pair        : " + " | ".join(
        f"{k} {v}" for k, v in named["verdicts"].items()))
    if named["terminal_by_status"]:
        print("  terminal named goals by status  : " + " | ".join(
            f"{k} {v}" for k, v in named["terminal_by_status"].items()))
    print("  ^ A goal id cited in a defer has a ROLE this report cannot read (the "
          "clearer, a sibling, a\n    handoff pointer, provenance), and the "
          "other-goal band overstates real goal-waits ~6x: a\n    reported row is "
          "a row to OPEN, never proof of a stale defer. changed_since_defer is the "
          "weak\n    signal (a claim, release or note moves a live goal's "
          "last_modified); an evicted goal has no\n    timestamp. unresolved and "
          "ambiguous are NOT clean: no record, or no single record, was found.")
    print(f"\nREPORTED ROWS: {named['rows_reported']} (a named goal is terminal, or "
          "changed after the defer was written)\n")
    shown = named["reported"][: args.limit] if args.limit else named["reported"]
    for r in shown:
        print(f"--- {r['goal_id']}  [{r['src']}{':' + r['agent'] if r['agent'] else ''}]"
              f"  status={r['status']}  deferred={r['defer_set_at']}")
        print(f"    DEFER : {str(r['defer_reason'])[:280]}")
        for n in r["named"]:
            where = (f"{n['store']}/{n['disposition']} status={n['status']} "
                     f"modified={n['last_modified']}" if "store" in n
                     else f"stores={n['stores']}")
            print(f"    NAMES : {n['id']} -> {n['verdict']} ({where})")
    if args.limit and named["rows_reported"] > args.limit:
        print(f"\n({named['rows_reported'] - args.limit} further reported row(s) not "
              f"printed — --limit {args.limit} was in effect. NOT a clean tail.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
