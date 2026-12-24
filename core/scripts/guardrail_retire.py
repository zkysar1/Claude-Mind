#!/usr/bin/env python3
"""guardrail_retire.py - D1 LLM-reviewed guardrail cluster retirement engine ().

Implements the D1 design (relevance-aware cluster-resurgence refresh, rb-2338), the
guardrail instantiation of the shared cluster-refresh pattern whose reference
instantiation is tree_archive.py (D2, g-303-29). D1 mirrors D2 Sections 2/3/4 with
a guardrail-specific Section 1.

  - compute_cluster(guard_id): cluster of ACTIVE guardrails sharing ANY of signal
    A (shared category, with a CATEGORY_COHESION_FLOOR so the coarse `category`
    field does not collapse a 100+-member category into one cluster) / B (shared
    source-incident token parsed from the free-text `source`) / C (tags Jaccard >=
    floor). MAX_CLUSTER_SIZE guard: if a candidate's cluster blows past the cap,
    the signals are too loose for it - fall back to B-only (source-incident, the
    tightest signal).
  - scan: emit stale ACTIVE candidates (effective-relevance staleness > threshold)
    + each candidate's cluster + refresh-eligibility (a member retrieved/fired
    within the lookback window => refresh the whole cluster, skip retire) + the
    guard-707 doc-reference pre-gate result.
  - apply <id> <verdict>: keep | refresh | retire | revise. Returns a MUTATION
    PLAN (list of {id, field, value}); the guardrail-retire.sh wrapper executes
    the plan via guardrails-update-field.sh (world/guardrails.jsonl is own-cloud
    append-JSONL per guard-832 - the engine never writes it directly).
      * retire is HARD-refused when the guard is doc-referenced (guard-707), unless
        `--override-doc-ref "<why>"` is given (g-115-11565): the plan then also writes
        a retirement_reason naming the citing line(s). That override bypasses this gate
        only; the allowlist and the dormancy gate still apply.
      * retire is natural-gated dormant (retires_per_pass: 0) unless --force.
      * reversibility: retire is a status flip active->retired, NOT a delete.
  - restore <id>: undo a retire (status retired->active).

INVARIANTS (design Section 5 / verify-before-assuming-applied-to-deletion):
  - ACTIVE ONLY. status != active guardrails are NEVER candidates and NEVER
    cluster members.
  - DEFAULT-TO-KEEP. No relevance signal => not eligible (not retired). The LLM
    review prompt (assembled by the caller) defaults to keep under uncertainty -
    a wrongly-retired guardrail removes a SAFETY check.
  - guard-707 HARD keep. A guard cited by ID in a LIVE framework file
    (CLAUDE.md / .claude/skills / .claude/rules / core/config) or in this
    world's own documents (conventions/ and knowledge/tree/, guard-7787),
    EXCLUDING .history/, is load-bearing even at evidence=0 and is never retired.
    SCOPED BY ORIGIN (g-115-11565): an id cited in promoted framework text names the
    FRONTIER world's record, and guardrail stores are per world (guard-5545). So on a
    world whose `self_role` (world/config/compatibility.yaml) is not "frontier", only the
    forged skills that world registered count as framework citations (the world's
    own documents count on every world). An unreadable role or registry keeps the
    full corpus (default-to-keep).
  - SINGLE-WRITER for last_relevant_at + status=retired (guard-155/rb-254): only
    this engine's plan (executed by guardrail-retire.sh via guardrails-update-
    field.sh) writes them.
  - NATURAL-GATED DORMANT (guard-348): `retires_per_pass: 0` in the config block
    means the autonomous lane scans + reviews + applies keep/refresh but applies
    ZERO retire verdicts. Raise it above 0 to activate destructive retirement.
    No `enabled:` boolean - the cap-of-0 IS the gate.

Pure helpers (_jaccard, _parse_date, _parse_source_incident_token, _guard_signals,
effective_relevance, staleness_days, _is_active, _compute_cluster_pure,
_verdict_mutations) import NOTHING from _paths, so the unit tests import this
module without a configured WORLD_DIR. Disk-backed functions (scan/apply/restore/
compute_cluster/doc_referenced) import _paths lazily.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import yaml

# Defaults mirror the d1-cluster-retirement-design.md Section 6 values. The live
# values come from core/config/aspirations.yaml -> guardrail_retirement (loaded by
# _load_config); these are the fallback when the block is absent.
_DEFAULTS = {
    "retire_threshold_days": 180,      # RETIRE_THRESHOLD_DAYS (user-set, conservative)
    "refresh_lookback_days": 60,       # REFRESH_LOOKBACK_DAYS
    "tag_jaccard_floor": 0.5,          # TAG_JACCARD_FLOOR
    "category_cohesion_floor": 40,     # CATEGORY_COHESION_FLOOR
    "max_cluster_size": 30,            # MAX_CLUSTER_SIZE (fallback to B-only)
    "retires_per_pass": 0,             # natural gate: 0 == dormant
    "allowlist": [],                   # class-(b1)+(b3) guard ids: never retire
}

# Framework files/dirs grep'd for the guard-707 doc-reference HARD-keep pre-gate.
# .history/ is EXCLUDED (copy-on-write snapshots inflate match counts ~78x -
# the exact inflation guard-707 names). Paths are repo-root-relative.
_DOC_REF_TARGETS = ("CLAUDE.md", ".claude/skills", ".claude/rules", "core/config")
_HISTORY_EXCLUDE = ".history"

# The per-world documents a guardrail id is cited from (guard-7787), relative to the
# world dir: this world's own text about its own records, so every role scope reads
# them. Document suffixes only: a backup or a ledger is not a live citation.
_WORLD_DOC_REF_TARGETS = ("conventions", "knowledge/tree")
_WORLD_DOC_SUFFIXES = frozenset({".md", ".yaml", ".yml", ".json", ".txt"})


# ---------------------------------------------------------------------------
# Pure helpers - NO _paths import (unit-testable without WORLD_DIR).
# ---------------------------------------------------------------------------

def _jaccard(a, b):
    """Jaccard similarity of two sets. 0.0 when both empty (no shared meaning)."""
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 0.0
    union = sa | sb
    if not union:
        return 0.0
    return len(sa & sb) / len(union)


def _parse_date(value):
    """ISO date/datetime string -> date, or None. Tolerant of trailing time."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:10]).date()
    except (ValueError, TypeError):
        return None


# Signal-B incident-token patterns (design Section 0 fact 2: `source` is free-text,
# so a STABLE incident token is parsed out - NOT whole-string equality). Order
# matters: the session-<agent>-<date> prefix is checked first, then a leading
# g-NNN-NN / g-xw-<ts>-NN / rb-NNN / asp-NNN id. Free-text source with no parseable
# token contributes NO signal-B edge (returns None - not a wildcard match).
_TOKEN_PATTERNS = (
    re.compile(r"^(session-[a-z0-9]+-\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    # : g- branch admits both g-NNN-NN and the cross-world g-xw-<ts>-NN
    # form so an xw-goal-sourced guardrail still yields a signal-B clustering token.
    re.compile(r"^(g-(?:\d+-\d+|xw-\d{8}T\d{6}-\d{2})|rb-\d+|asp-\d+)", re.IGNORECASE),
)


def _parse_source_incident_token(source):
    """Parse a stable incident token from a guardrail's free-text `source`.

    Returns the `session-<agent>-<date>` prefix OR a leading `g-NNN-NN` /
    `rb-NNN` / `asp-NNN` id (lower-cased), or None when no token is parseable.
    None means "no signal-B edge" (NOT a wildcard) - two guards both with
    unparseable sources do NOT cluster on B."""
    if not source or not isinstance(source, str):
        return None
    s = source.strip()
    for pat in _TOKEN_PATTERNS:
        m = pat.match(s)
        if m:
            return m.group(1).lower()
    return None


def _guard_signals(record):
    """Extract the {category, token, tags} cluster signals from a guardrail record.

    category : top-level `category` (coarse - signal A is cohesion-floored).
    token    : parsed incident token from `source` (signal B), or None.
    tags     : set of `tags` (signal C, Jaccard-floored).
    """
    tags = record.get("tags") or []
    if not isinstance(tags, (list, tuple, set)):
        tags = []
    return {
        "category": record.get("category"),
        "token": _parse_source_incident_token(record.get("source")),
        "tags": set(tags),
    }


def _utilization(record, counters=None):
    """The record's utilization counters — sidecar-aware ().

    `counters` is the caller-supplied sidecar map (id -> counters). It is a
    PARAMETER rather than a load so this module keeps depending on stdlib +
    yaml ALONE at import time; the seam pulls in `_paths`, which resolves
    WORLD_DIR at import. Same reasoning (and same lazy-import shape) as the
    `from _paths import PROJECT_ROOT` already inside `scan`. Default None =>
    read the embedded field, byte-identical to pre-seam behaviour.

    THIS IS THE RETIREMENT ENGINE'S CLOCK, and it fails in the destructive
    direction. Once the writer lands, the embedded counters are a frozen
    pre-split snapshot, so a guardrail retrieved or fired yesterday would read
    as never-touched. That feeds BOTH paths that decide destruction: staleness
    (makes it a retire candidate) and refresh-eligibility (removes the
    cluster's protection). Both fail toward retiring, so a stale read here
    inverts this engine's own DEFAULT-TO-KEEP invariant on exactly the
    guardrails that are most in use.
    """
    if counters:
        # Deferred, and deliberately inside the `counters` branch — see above.
        # Reusing `utilization_of` rather than re-typing its sidecar-wins
        # precedence keeps one implementation of that rule (guard-2676).
        from _utilization_store import utilization_of as _uo
        return _uo(record, counters)
    return record.get("utilization") or {}


def _last_active(record, counters=None):
    """last_active_at lives under `utilization` (stamped when times_active
    increments, once the daemon stamp ships - design Section 2). Absent today;
    read gracefully so the engine works pre-stamp."""
    return _utilization(record, counters).get("last_active_at")


def _last_retrieved(record, counters=None):
    return _utilization(record, counters).get("last_retrieved")


def effective_relevance(record, counters=None):
    """max(last_retrieved, last_active_at, last_relevant_at-or-created).

    last_relevant_at defaults (semantically) to `created` - guardrails have no
    `last_updated`, so `created` is the always-present back-fill (design Section
    2). Returns None only when the record carries NO date signal at all
    (default-to-keep: a guard with no relevance clock is never eligible).
    """
    lr = _parse_date(_last_retrieved(record, counters))
    la = _parse_date(_last_active(record, counters))
    lra = _parse_date(record.get("last_relevant_at")) or _parse_date(record.get("created"))
    candidates = [d for d in (lr, la, lra) if d is not None]
    if not candidates:
        return None
    return max(candidates)


def staleness_days(record, today, counters=None):
    """Days since effective_relevance, or None when no relevance signal."""
    er = effective_relevance(record, counters)
    if er is None:
        return None
    return (today - er).days


def _is_active(record):
    """Only status==active guardrails are candidates / cluster members."""
    return record.get("status") == "active"


def _compute_cluster_pure(guard_id, records,
                          category_cohesion_floor=40,
                          tag_jaccard_floor=0.5,
                          max_cluster_size=30):
    """Cluster(g) = { h active : A(g,h) OR B(g,h) OR C(g,h) }, g in Cluster(g).

    records : dict guard_id -> record (ACTIVE guardrails ONLY; callers pre-filter
              so non-active guards are excluded from membership entirely - Section
              1 edge iv). Returns a set of guard ids. Reflexive.

    Signal A (shared category) is COHESION-FLOORED: it is admitted as a STANDALONE
    edge only when the candidate's category has < category_cohesion_floor active
    members. In a large category, a same-category pair needs ALSO B or C - the
    guardrail analog of D2's MAX_CLUSTER_SIZE guard, applied at the signal level
    because the dominant signal (category) is the coarse one.

    Signal B (source-incident token) and C (tags Jaccard >= floor) are always
    admitted. MAX_CLUSTER_SIZE scope guard: if the A/B/C cluster still exceeds the
    cap, fall back to B-ONLY (source-incident, the tightest signal).
    """
    if guard_id not in records:
        return {guard_id}

    g_sig = _guard_signals(records[guard_id])
    g_cat, g_token, g_tags = g_sig["category"], g_sig["token"], g_sig["tags"]

    # Category cohesion: is signal A admissible as a standalone edge for g?
    cat_sizes = Counter(
        r.get("category") for r in records.values() if r.get("category")
    )
    a_standalone = g_cat is not None and cat_sizes.get(g_cat, 0) < category_cohesion_floor

    def _members(b_only=False):
        out = {guard_id}
        for m_id, m in records.items():
            if m_id == guard_id:
                continue
            m_sig = _guard_signals(m)
            b = g_token is not None and m_sig["token"] == g_token
            if b_only:
                if b:
                    out.add(m_id)
                continue
            a = g_cat is not None and m_sig["category"] == g_cat
            c = bool(g_tags) and bool(m_sig["tags"]) and \
                _jaccard(g_tags, m_sig["tags"]) >= tag_jaccard_floor
            # A standalone only in small (cohesive) categories; in large
            # categories A needs a co-occurring B or C for the same pair.
            edge = b or c or (a and a_standalone)
            if edge:
                out.add(m_id)
        return out

    cluster = _members(b_only=False)
    if len(cluster) > max_cluster_size:
        # Signals too loose for this candidate - fall back to B-only (Section 1).
        cluster = _members(b_only=True)
    return cluster


_VALID_VERDICTS = ("keep", "refresh", "retire", "revise")


def _verdict_mutations(guard_id, verdict, cluster, today_iso, reason=""):
    """PURE map verdict -> {mutations, actions}. No I/O, no gating (the disk-backed
    apply() does the doc-707 + dormancy gating before calling this).

    mutations : list of {id, field, value} the .sh executes via
                guardrails-update-field.sh.
    actions   : non-mutation follow-ups (e.g. revise files an Apply goal) the .sh
                surfaces for the caller to act on.
    """
    if verdict == "keep":
        muts = [{"id": guard_id, "field": "last_relevant_at", "value": today_iso}]
        return muts, []
    if verdict == "refresh":
        # Refresh the WHOLE cluster: last_relevant_at := today for every member.
        muts = [{"id": m, "field": "last_relevant_at", "value": today_iso}
                for m in sorted(cluster)]
        return muts, []
    if verdict == "revise":
        # Still relevant, just stale-worded: stamp relevant + file an Apply goal.
        muts = [{"id": guard_id, "field": "last_relevant_at", "value": today_iso}]
        actions = [{"type": "file_revise_goal", "guard_id": guard_id,
                    "note": reason or "guardrail rule text drifted - update it"}]
        return muts, actions
    # verdict == "retire": status flip active -> retired (reversible, NOT delete).
    muts = [{"id": guard_id, "field": "status", "value": "retired"}]
    return muts, []


# ---------------------------------------------------------------------------
# Config (natural-gated). Lazy _paths import.
# ---------------------------------------------------------------------------

def _load_config():
    """Read core/config/aspirations.yaml -> guardrail_retirement, merged over
    defaults. Fail-open to defaults (dormant) on any error."""
    cfg = dict(_DEFAULTS)
    try:
        from _paths import CONFIG_DIR
        path = Path(CONFIG_DIR) / "aspirations.yaml"
        if path.exists():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            block = data.get("guardrail_retirement")
            if isinstance(block, dict):
                cfg.update({k: block[k] for k in block if k in _DEFAULTS})
    except Exception:
        pass
    return cfg


def truth_event_for(verdict, reason=""):
    """(ledger_verdict, evidence_ref) for an APPLIED verdict, or None to skip.

    The confidence-calibration ledger's vocabulary (g-306-399 outcome 2, this
    lane being the SECOND truth-event surface after adjudication-lane). PURE and
    importable on purpose: the same shape as adjudication-lane.py::entry_verdict,
    so the mapping is testable without a daemon, a world, or a mutation. The
    wrapper calls it only AFTER its mutation loop succeeds -- see
    guardrail-retire.sh step 3 for why capture cannot live in `apply()`, which
    returns a PLAN and never writes.

    None means "not a truth event for this ledger", and there is exactly ONE
    such case: a `retire` carrying no reason. g-306-399 excludes utilization-only
    retirements ("popularity is not truth"), and this lane's retire verdict is
    driven by staleness + `effective_relevance` scoring, so a bare retire IS that
    shape. A retire with a stated reason is a content judgement and is kept.

    keep/refresh -> survived: a reviewer looked and the claim stood. These are
    the rows a calibration table needs for its DENOMINATOR -- a ledger that
    records only refutations can only ever report total miscalibration, which is
    the inverse of the defect g-115-9063 found on the sibling surface (a ledger
    100% "survived" could only ever report perfect calibration).
    revise -> revised, NOT refuted: `_verdict_mutations` calls that verdict
    "still relevant, just stale-worded", so the CLAIM stood and the wording did
    not. `revised` is a distinct ledger verdict precisely for that case.
    """
    reason = (reason or "").strip()
    mapped = {"keep": "survived", "refresh": "survived",
              "revise": "revised", "retire": "refuted"}.get(verdict)
    if mapped is None:
        return None
    if verdict == "retire" and not reason:
        return None
    return mapped, (reason or None)


def is_dormant(cfg=None):
    """Natural gate (guard-348): retires_per_pass <= 0 => dormant (no retire
    verdicts auto-applied). Scan/keep/refresh remain available."""
    cfg = cfg or _load_config()
    try:
        return int(cfg.get("retires_per_pass", 0)) <= 0
    except (TypeError, ValueError):
        return True


# ---------------------------------------------------------------------------
# guard-707 doc-reference pre-gate (HARD keep). Disk-backed.
# ---------------------------------------------------------------------------

def _registered_forged_skills(world_dir):
    """Directory names of the forged skills registered in <world_dir>/forged-skills.yaml
    (g-115-11565), or None when the registry is missing, does not parse, or has no
    `skills:` mapping.

    None and an empty set mean different things on purpose: None sends the caller back to
    the FULL corpus (an unreadable registry must not remove protection), while an empty
    set is a registry that parsed and genuinely lists no skill. A key that is not a plain
    directory name (a path separator, a leading dot) is dropped, so a registry can never
    point the corpus outside .claude/skills/.
    """
    try:
        data = yaml.safe_load(
            (Path(world_dir) / "forged-skills.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return None
    skills = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(skills, dict):
        return None
    names = (str(k) for k in skills)
    return frozenset(n for n in names
                     if n and not n.startswith(".") and "/" not in n and "\\" not in n)


def _doc_ref_scope(world_dir=None):
    """Which framework files may cite a record in THIS world's guardrail store ().

    None           -> every _DOC_REF_TARGETS file (the behaviour before this scoping).
    frozenset(...) -> only the forged skills this world registered.

    A guardrail id cited in promoted framework text names the FRONTIER world's record, and
    the guardrail store is per world (guard-5545): on any other world the same bare id is an
    unrelated local rule, so counting that text refused unrelated retirements (6 of the 8
    hard-keep refusals measured on one downstream world were bare-id collisions). The frontier
    is read from the world's own `self_role` (world/config/compatibility.yaml), the field
    run-full-suite's frontier_world marker already reads for the same question. Default-to-keep:
    a role that is absent, blank or unreadable, or a registry that is, yields None.
    """
    try:
        if world_dir is None:
            from _paths import WORLD_DIR
            world_dir = WORLD_DIR
        from _release_train import self_role
        role = self_role(world_dir)
    except Exception:
        return None
    if role is None or role == "frontier":
        return None
    return _registered_forged_skills(world_dir)


def _read_doc_corpus(repo_root, scope=None):
    """Read the live framework files that can cite a guardrail (EXCLUDING .history/)
    once into [(relpath, text)]. Built once per scan so the doc-reference check is
    O(files) not O(files * candidates).

    `scope` is _doc_ref_scope's answer: None reads every _DOC_REF_TARGETS file, a set of
    forged-skill names reads only .claude/skills/<name>/ for each (g-115-11565)."""
    root = Path(repo_root)
    if scope is None:
        targets = [root / t for t in _DOC_REF_TARGETS]
    else:
        targets = [root / ".claude" / "skills" / name for name in sorted(scope)]
    corpus = []
    for p in targets:
        if not p.exists():
            continue
        files = [p] if p.is_file() else [
            f for f in p.rglob("*")
            if f.is_file() and _HISTORY_EXCLUDE not in f.parts
        ]
        for f in files:
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except (OSError, UnicodeDecodeError):
                continue
            corpus.append((str(f.relative_to(root)).replace("\\", "/"), text))
    return corpus


def _read_world_corpus(world_dir=None):
    """[("world/<relpath>", text)] of this world's conventions and knowledge tree,
    EXCLUDING .history/. `world_dir` defaults to the configured world; the list is
    empty when it cannot be resolved, as _doc_corpus is for an unresolved checkout."""
    if world_dir is None:
        try:
            from _paths import WORLD_DIR
        except Exception:
            return []
        world_dir = WORLD_DIR
    if world_dir is None:
        return []
    root = Path(world_dir)
    corpus = []
    for target in _WORLD_DOC_REF_TARGETS:
        for f in (root / target).rglob("*"):
            if (_HISTORY_EXCLUDE in f.parts or f.suffix.lower() not in _WORLD_DOC_SUFFIXES
                    or not f.is_file()):
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            corpus.append(("world/" + f.relative_to(root).as_posix(), text))
    return corpus


def _id_pattern(guard_id):
    """The compiled matcher for a citation of `guard_id`, shared by doc_referenced and
    doc_citations (g-115-11565) so the two cannot disagree about what counts as one."""
    # Word-boundary match (): a raw substring containment check (the
    # `in`-operator on each corpus text) lets a short guard ID (e.g. guard-14)
    # collide with any longer cited ID sharing
    # its prefix (guard-147), permanently shielding low-ID guards (guard-1..99)
    # from retirement even when genuinely dormant. The over-keep direction is
    # SAFE (doc_referenced is a HARD-KEEP gate, so the error never wrong-retires),
    # but unlike the Layer-D coarse-match case (coarse-match-resilience tree node),
    # there is NO downstream forced-analytical-pass to correct it — the over-keep
    # is silent and permanent, so precision matters here. The trailing `(?![0-9])`
    # blocks the guard-14-vs-guard-147 digit collision; the leading
    # `(?<![A-Za-z0-9])` blocks partial-word matches (e.g. xguard-14). `re` is
    # imported at module level; the caller compiles once, then searches each corpus entry.
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(str(guard_id)) + r"(?![0-9])")


def doc_referenced(guard_id, repo_root=None, corpus=None, world_dir=None):
    """True if `guard_id` is cited by ID in a LIVE framework file or world document,
    EXCLUDING .history/ (guard-707: copy-on-write snapshots inflate match counts ~78x).

    Returns (referenced: bool, files: list[str]). A doc-referenced guard is
    load-bearing even at evidence=0 (the doc reference IS active use) - HARD keep.
    Stdlib only (no grep subprocess, no daemon) so it is testable against a tmp
    repo. Pass `corpus` (from _guard_corpus) to amortize the file reads across
    many candidates; otherwise it builds the corpus for this single check, scoped by
    the role of `world_dir` (default: the live world; g-115-11565).
    """
    if corpus is None:
        corpus, _scope = _guard_corpus(repo_root, world_dir)
    pat = _id_pattern(guard_id)
    # The substring test is a necessary condition that keeps a scan cheap: the pattern
    # search alone takes about a second per id over the framework and world documents.
    hits = [rel for rel, text in corpus if str(guard_id) in text and pat.search(text)]
    return (bool(hits), hits)


def _doc_corpus(repo_root=None, world_dir=None):
    """(corpus, scope): the framework files that may cite a guardrail of THIS world, and the
    _doc_ref_scope that chose them (g-115-11565). `repo_root` defaults to the live checkout;
    when it cannot be resolved the corpus is empty, so nothing counts as cited (fail-open,
    as the per-candidate path always was)."""
    if repo_root is None:
        try:
            from _paths import PROJECT_ROOT
            repo_root = PROJECT_ROOT
        except Exception:
            return [], None
    scope = _doc_ref_scope(world_dir)
    return _read_doc_corpus(repo_root, scope), scope


def _guard_corpus(repo_root=None, world_dir=None):
    """(corpus, scope) a guardrail retire is judged against: the role-scoped framework
    files (_doc_corpus) plus this world's own documents (_read_world_corpus).
    bulk-retire-dead-entries.py takes _doc_corpus alone and reads the world itself."""
    corpus, scope = _doc_corpus(repo_root, world_dir)
    return corpus + _read_world_corpus(world_dir), scope


def _corpus_summary(corpus, scope):
    """What a result says about the corpus it read, so a narrowed run is never mistaken
    for a full one (guard-3252: a scanner prints its own corpus size; g-115-11565)."""
    return {"scope": "full" if scope is None else "forged-skills", "files": len(corpus),
            "world_files": sum(1 for rel, _ in corpus if rel.startswith("world/"))}


_CITATIONS_SHOWN = 3     # citing lines a refusal or an override NAMES; the rest are counted
_EXCERPT_WIDTH = 140


def _one_line(text):
    """Collapse every whitespace run (tab, CR, LF, ...) to one space. guardrail-retire.sh
    ships each mutation as ONE tab-separated line, so a value must carry none of them
    (g-115-11565)."""
    return " ".join(str(text).split())


def _excerpt(line, pat):
    """The citing line, collapsed to one line and windowed around the match so a long
    line still shows the id."""
    flat = _one_line(line)
    m = pat.search(flat)
    lo = max(0, (m.start() if m else 0) - 60)
    hi = min(len(flat), lo + _EXCERPT_WIDTH)
    return ("..." if lo else "") + flat[lo:hi] + ("..." if hi < len(flat) else "")


def doc_citations(guard_id, corpus):
    """Every LINE of `corpus` that cites `guard_id`, in corpus order:
    [{file, line, excerpt}]. The line-level detail behind a doc_referenced hit, for the
    refusal and for the override audit (g-115-11565). Lines are numbered as grep -n
    numbers them (split on newlines only)."""
    pat = _id_pattern(guard_id)
    out = []
    for rel, text in corpus:
        if not pat.search(text):
            continue
        for n, line in enumerate(text.split("\n"), 1):
            if pat.search(line):
                out.append({"file": rel, "line": n, "excerpt": _excerpt(line, pat)})
    return out


def _override_reason(justification, citations, total):
    """The retirement_reason an override leaves on the record: the justification plus the
    citing line(s) it passed, as ONE line (g-115-11565)."""
    named = "; ".join('%s:%d "%s"' % (c["file"], c["line"], c["excerpt"]) for c in citations)
    more = " (+%d more)" % (total - len(citations)) if total > len(citations) else ""
    return _one_line("doc-reference hard keep overridden: %s | citing: %s%s"
                      % (justification, named, more))


# ---------------------------------------------------------------------------
# Disk-backed operations. Lazy _paths import.
# ---------------------------------------------------------------------------

def _guardrails_path():
    from _paths import WORLD_DIR
    return Path(WORLD_DIR) / "guardrails.jsonl"


def _read_guardrails(path=None):
    """Read world/guardrails.jsonl into {id -> record}. READ-ONLY (the engine
    never writes the store directly - guard-832). Returns ALL records keyed by id;
    callers filter to status==active for candidacy/membership."""
    path = path or _guardrails_path()
    records = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rid = rec.get("id")
                if rid:
                    records[rid] = rec   # last-writer-wins on duplicate ids
    except OSError:
        return {}
    return records


def _active_records(records):
    return {k: v for k, v in records.items() if _is_active(v)}


def compute_cluster(guard_id, records=None, cfg=None):
    """Disk-backed cluster for a live guardrail id (reads world/guardrails.jsonl)."""
    cfg = cfg or _load_config()
    if records is None:
        records = _read_guardrails()
    active = _active_records(records)
    return _compute_cluster_pure(
        guard_id, active,
        category_cohesion_floor=cfg["category_cohesion_floor"],
        tag_jaccard_floor=cfg["tag_jaccard_floor"],
        max_cluster_size=cfg["max_cluster_size"],
    )


def scan(today=None, scope_category=None, cfg=None, records=None, repo_root=None,
         counters=None, world_dir=None):
    """Emit stale ACTIVE candidates + clusters + refresh-eligibility + the
    guard-707 doc-grep result. READ-ONLY (writes nothing). Returns a
    JSON-serialisable dict.

    `counters` (g-358-05): the utilization sidecar map. Loaded ONCE here and
    threaded to every relevance read below, so a scan cannot mix sidecar and
    embedded reads across candidates. Pass {} to force embedded reads (tests);
    pass a dict to supply one.
    """
    cfg = cfg or _load_config()
    today = today or date.today()
    if records is None:
        records = _read_guardrails()
    active = _active_records(records)

    # Load the sidecar ONCE per scan. Fail-open to {} => embedded reads, i.e.
    # exactly today's behaviour — same shape as the repo_root resolution below.
    # Fail-open is the correct direction here and is worth stating: an empty
    # map degrades to the pre-split read, whereas raising would take down a
    # READ-ONLY scan over a counter store that is advisory by design.
    if counters is None:
        try:
            from _utilization_store import load_counters as _load_counters
            counters = _load_counters("guardrails")
        except Exception:
            counters = {}

    threshold = cfg["retire_threshold_days"]
    lookback = cfg["refresh_lookback_days"]
    allowlist = set(cfg.get("allowlist") or [])

    # Build the guard-707 doc-reference corpus ONCE so the per-candidate check is
    # O(files) not O(files * candidates). _guard_corpus resolves both roots lazily; a
    # root that cannot be resolved contributes nothing, so nothing in it counts as
    # cited - the same fail-open behavior as the per-candidate path it replaces.
    # The corpus is scoped by this world's role (); the result names which.
    doc_corpus, doc_scope = _guard_corpus(repo_root, world_dir)

    candidates = []
    for gid, rec in active.items():
        if scope_category and rec.get("category") != scope_category:
            continue
        sd = staleness_days(rec, today, counters)
        if sd is None or sd <= threshold:
            continue
        cluster = _compute_cluster_pure(
            gid, active,
            category_cohesion_floor=cfg["category_cohesion_floor"],
            tag_jaccard_floor=cfg["tag_jaccard_floor"],
            max_cluster_size=cfg["max_cluster_size"],
        )
        # Refresh-eligible: any cluster member retrieved OR fired within lookback.
        refresh_eligible = False
        for m in cluster:
            mr = active.get(m, {})
            for d in (_parse_date(_last_retrieved(mr, counters)),
                      _parse_date(_last_active(mr, counters))):
                if d is not None and (today - d).days <= lookback:
                    refresh_eligible = True
                    break
            if refresh_eligible:
                break
        ref, ref_files = doc_referenced(gid, corpus=doc_corpus)
        candidates.append({
            "id": gid,
            "rule": str(rec.get("rule", ""))[:160],
            "category": rec.get("category"),
            "source": rec.get("source"),
            "created": rec.get("created"),
            "last_retrieved": _last_retrieved(rec, counters),
            "last_active_at": _last_active(rec, counters),
            "last_relevant_at": rec.get("last_relevant_at"),
            "times_active": _utilization(rec, counters).get("times_active", 0),
            "staleness_days": sd,
            "cluster": sorted(cluster),
            "cluster_size": len(cluster),
            "refresh_eligible": refresh_eligible,
            "doc_referenced": ref,           # guard-707 HARD-keep pre-gate result
            "doc_reference_files": ref_files,
            "allowlisted": gid in allowlist,  # class-(b1)/(b3) HARD keep
        })

    candidates.sort(key=lambda c: c["staleness_days"], reverse=True)
    return {
        "today": today.isoformat(),
        "config": cfg,
        "dormant": is_dormant(cfg),
        "doc_ref_corpus": _corpus_summary(doc_corpus, doc_scope),
        "active_count": len(active),
        "candidate_count": len(candidates),
        "candidates": candidates,
    }


def apply(guard_id, verdict, today=None, cfg=None, force=False, reason="",
          records=None, repo_root=None, world_dir=None, doc_ref_override=None):
    """Compute the per-candidate verdict MUTATION PLAN. Returns a dict; the
    guardrail-retire.sh wrapper executes `mutations` via guardrails-update-field.sh
    (the engine never writes world/guardrails.jsonl directly - guard-832).

    Gating performed here (disk-backed) BEFORE emitting a retire plan:
      - guard-707 doc-reference HARD keep: a doc-referenced guard is NEVER retired,
        unless `doc_ref_override` (a non-empty justification) says the citing line
        does not mean this record (g-115-11565). The plan then LEADS with a
        retirement_reason mutation naming that line, so the audit lands before the
        status flip; a blank justification is an error, never a quiet refusal.
      - natural-gate dormancy (retires_per_pass: 0) unless --force.
      - allowlist (class-(b1)/(b3)): NEVER retired.
    `world_dir` is the world whose role scopes the doc-reference corpus (a test seam).
    """
    if verdict not in _VALID_VERDICTS:
        raise ValueError("invalid verdict: %r (expected one of %s)"
                         % (verdict, ", ".join(_VALID_VERDICTS)))
    cfg = cfg or _load_config()
    today = today or date.today()
    today_iso = today.isoformat()
    if records is None:
        records = _read_guardrails()

    rec = records.get(guard_id)
    if rec is None:
        return {"ok": False, "id": guard_id, "verdict": verdict,
                "error": "guard_not_found"}

    corpus_info = None     # set on a retire: which corpus the doc-reference gate read
    bypassed = None        # set when an override actually passed a doc-reference hit
    if verdict == "retire":
        override = None
        if doc_ref_override is not None:
            override = _one_line(doc_ref_override)
            if not override:
                return {"ok": False, "id": guard_id, "verdict": verdict,
                        "error": "override_justification_required",
                        "detail": "--override-doc-ref needs a non-empty justification: "
                                  "say why the citing line does not mean this record"}
        if rec.get("status") == "retired":
            return {"ok": False, "id": guard_id, "verdict": verdict,
                    "error": "already_retired"}
        # guard-707 HARD keep: doc-referenced guards are never retired - unless the
        # caller overrides with a justification, which is recorded ().
        corpus, scope = _guard_corpus(repo_root, world_dir)
        corpus_info = _corpus_summary(corpus, scope)
        ref, ref_files = doc_referenced(guard_id, corpus=corpus)
        if ref:
            cites = doc_citations(guard_id, corpus)
            shown = cites[:_CITATIONS_SHOWN]
            if override is None:
                return {"ok": False, "id": guard_id, "verdict": verdict,
                        "error": "doc_referenced_hard_keep",
                        "detail": "cited in live framework or world file(s): %s (guard-707). If the "
                                  "citing line names a different record than this one, "
                                  "re-run with --override-doc-ref \"<justification>\""
                                  % ", ".join(ref_files[:5]),
                        "doc_reference_files": ref_files,
                        "citations": shown, "citations_total": len(cites),
                        "doc_ref_corpus": corpus_info}
            bypassed = {"justification": override, "citations": shown,
                        "citations_total": len(cites)}
        # allowlist (class-(b1) rare-but-critical / (b3) constitutional).
        if guard_id in set(cfg.get("allowlist") or []):
            return {"ok": False, "id": guard_id, "verdict": verdict,
                    "error": "allowlisted",
                    "detail": "class-(b1)/(b3) allowlist - never auto-retire"}
        # natural gate: dormant unless forced (manual/test) or cap raised.
        if is_dormant(cfg) and not force:
            return {"ok": False, "id": guard_id, "verdict": verdict,
                    "error": "dormant",
                    "detail": "guardrail_retirement.retires_per_pass=0 "
                              "(natural-gated dormant); pass --force or raise the "
                              "cap to retire"}

    cluster = sorted(compute_cluster(guard_id, records=records, cfg=cfg)) \
        if verdict == "refresh" else [guard_id]
    mutations, actions = _verdict_mutations(
        guard_id, verdict, cluster, today_iso, reason=reason)
    out = {"ok": True, "id": guard_id, "verdict": verdict,
           "mutations": mutations, "actions": actions,
           "cluster": cluster if verdict == "refresh" else None}
    if corpus_info is not None:
        out["doc_ref_corpus"] = corpus_info
    if bypassed is not None:
        # First in the plan: the wrapper runs mutations in order and SKIPS the status flip
        # when this write fails, so a retired guard never lacks the record of why it passed
        # the hard keep ().
        mutations.insert(0, {"id": guard_id, "field": "retirement_reason",
                             "value": _override_reason(bypassed["justification"],
                                                       bypassed["citations"],
                                                       bypassed["citations_total"])})
        out["doc_ref_override"] = bypassed
    return out


def restore(guard_id, records=None):
    """Compute the mutation plan to undo a retire (status retired -> active)."""
    if records is None:
        records = _read_guardrails()
    rec = records.get(guard_id)
    if rec is None:
        return {"ok": False, "id": guard_id, "error": "guard_not_found"}
    if rec.get("status") != "retired":
        return {"ok": False, "id": guard_id, "error": "not_retired",
                "detail": "status=%s (restore only un-retires)" % rec.get("status")}
    return {"ok": True, "id": guard_id,
            "mutations": [{"id": guard_id, "field": "status", "value": "active"}]}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="D1 guardrail cluster retirement engine (g-303-31)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="emit stale active candidates + clusters")
    p_scan.add_argument("--scope-category", help="limit the scan to one category")
    p_scan.add_argument("--today", help="override today (ISO date) for testing")

    p_apply = sub.add_parser("apply", help="emit a per-candidate verdict mutation plan")
    p_apply.add_argument("id")
    p_apply.add_argument("verdict", choices=_VALID_VERDICTS)
    p_apply.add_argument("--reason", default="")
    p_apply.add_argument("--force", action="store_true",
                         help="bypass the natural-gate dormancy (manual/test retire)")
    p_apply.add_argument("--override-doc-ref", default=None, metavar="JUSTIFICATION",
                         help="retire only: pass the guard-707 doc-reference hard keep when "
                              "the citing line names a DIFFERENT record (e.g. promoted "
                              "framework text citing the frontier world's id). Records the "
                              "justification and the citing line(s) in retirement_reason; "
                              "the allowlist and the dormancy gate still apply (g-115-11565)")
    p_apply.add_argument("--today", help="override today (ISO date) for testing")

    p_restore = sub.add_parser("restore", help="emit the un-retire mutation plan")
    p_restore.add_argument("id")

    p_cluster = sub.add_parser("cluster", help="print the cluster of a guard id")
    p_cluster.add_argument("id")

    args = parser.parse_args(argv)
    today = _parse_date(getattr(args, "today", None))

    if args.cmd == "scan":
        out = scan(today=today, scope_category=args.scope_category)
        print(json.dumps(out, indent=2))
        return 0
    if args.cmd == "apply":
        out = apply(args.id, args.verdict, today=today,
                    force=args.force, reason=args.reason,
                    doc_ref_override=args.override_doc_ref)
        print(json.dumps(out, indent=2))
        return 0 if out.get("ok") else 1
    if args.cmd == "restore":
        out = restore(args.id)
        print(json.dumps(out, indent=2))
        return 0 if out.get("ok") else 1
    if args.cmd == "cluster":
        out = {"id": args.id, "cluster": sorted(compute_cluster(args.id))}
        print(json.dumps(out, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    try:
        from _stdio import reconfigure_stdio
        reconfigure_stdio()
    except Exception:
        pass
    sys.exit(main())
