#!/usr/bin/env python3
"""Shared matching module for knowledge tree node lookup.

Extracted from retrieve.py so that both retrieve.py (full retrieval) and
tree.py (lightweight find) can reuse the same matching logic.

Functions:
    find_nodes(text, nodes, entity_index, top, leaf_only)
        - High-level: match + score + limit. No sibling/parent inclusion.
    build_concept_index(nodes)
        - Build entity-term -> [node_keys] from .md front matter.
    _match_nodes(category, nodes, entity_index, concept_index)
        - Run 4 matching strategies for a single category.
    _include_siblings / _include_parents / _compute_match_score / _score_and_limit
        - Retrieval helpers (used by retrieve.py for full retrieval).
    parse_front_matter(md_path)
        - Extract YAML front matter from a .md file.
"""

import math
import re
import sys
from datetime import date, datetime
from pathlib import Path

# Ensure stdout/stderr handle unicode on all platforms (Windows cp1252 fix)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import _longpath_safe, resolve_file_path

# Match channel scores for ranking (higher = more relevant)
CHANNEL_SCORES = {
    "exact_key": 4.0,
    "substring": 3.0,
    "entity_index": 2.5,
    # : semantic eligibility via the persisted embedding index
    # (retrieve.load_tree_nodes, flag-gated embedding_tree_channel_enabled).
    # Scored like entity_index: a strong semantic hit is comparable evidence
    # to an entity-term hit; the cosine BONUS in the scorer differentiates
    # strong vs marginal semantic matches on top of this base.
    "embedding": 2.5,
    "concept": 2.0,
    "word_prefix": 1.5,
    # : whole-branch inclusion (retrieve.load_tree_nodes, data-gated by
    # the node mark, not a depth flag). Scored like sibling — it is the same
    # evidence class (a sibling of a direct match) that the mark makes
    # available at EVERY depth instead of deep-only.
    "whole_branch": 1.0,
    "sibling": 1.0,
    "parent": 0.5,
}

CAPABILITY_BONUS = {
    "MASTER": 0.5,
    "EXPLOIT": 0.3,
    "CALIBRATE": 0.1,
}

# Cosine-similarity bonus weight, applied on top of channel + depth +
# confidence + capability bonuses. cosine ∈ [0, 1] → bonus ∈ [0, COSINE_BONUS_WEIGHT].
# Tuned 2.0 so a fully-aligned query/node pair adds enough to outrank a
# generic-token match (e.g. word_prefix 1.5 + d3 1.5 = 3.0 base) while
# not overwhelming the depth/confidence signals on partial-cosine matches.
# Weight is the SCORING-LAYER tunable; the IDF math itself in tree_idf.py
# is parameter-free.
COSINE_BONUS_WEIGHT = 2.0

# Recency bonus parameters (P2 #10, 2026-05-10). One-sided positive bonus
# based on `last_updated` — recently-edited nodes get a small score boost,
# stable old knowledge gets ZERO bonus (no penalty). Asymmetric on purpose:
# a stale-but-correct node should not be demoted just for being stable.
# Decay: bonus = MAX_BONUS * exp(-age_days / TAU_DAYS).
#   age=0   → 0.50 bonus (full)
#   age=30  → 0.18 bonus
#   age=90  → 0.025 bonus
#   age=130 → 0.007 bonus (~zero, matches HISTORICAL_ANCHOR positioning)
#   missing last_updated → 0 bonus (legacy nodes pre-backfill)
# Source field is `last_updated` (content freshness), NOT `last_retrieved`
# (interest signal — would create runaway feedback if amplified by scoring).
RECENCY_MAX_BONUS = 0.5
RECENCY_TAU_DAYS = 30

# M-4 rehearsal-weighted decay defaults (overridden by tree.yaml retrieval: section).
# Frequently-retrieved nodes get a longer TAU so their recency bonus persists.
# Uses retrieval_count (monotonic counter, safe) -- NOT last_retrieved (incremented
# by scoring via _locked_bump_jsonl, which would create runaway feedback).
REHEARSAL_TAU_BASE = 30
REHEARSAL_TAU_MAX = 120
REHEARSAL_TAU_SCALE = 5.0
REHEARSAL_NEUTRAL_BELOW = 5

# The M-5 node provenance tag (DIRECT/INFERRED/SYNTHESIZED/HEARSAY) is RETIRED
# (, 2026-12-15): measured 0 of 3,055 nodes carrying the tag (census
# dead_slots section, positive control: 1,734 nodes with a confidence key), and
# no writer exists on any surface (tree.py write paths, tree writers, world
# scripts, skills — all searched). Its only consumer was a uniform multiplier on
# the confidence term, so retirement keeps the measured-effective scale as a
# plain constant: ranking is byte-identical for the untagged fleet (measured
# 2026-12-15 over 153 node-key queries, top-10: 0 order changes; changing or
# removing the scale instead changed 78 of 153 orderings — the multiplier
# scales ONLY the confidence term, so any re-value re-balances it against
# depth/capability/recency). Perception envelopes keep their own ProvenanceTag
# (perception_bus.py) — a runtime field, not a knowledge-tree one.
CONFIDENCE_SCALE = 0.9


def safe_num(value, default, *, rid="", field=""):
    """Coerce a record-sourced numeric field to float; on failure warn (naming
    the record and field) and return ``default`` — a malformed record costs
    ITSELF a scoring term, never the whole query (g-357-49).

    A hand-edited front matter or store record can carry a quoted number, a
    list, or arbitrary text where the scorer expects a number. Raw arithmetic
    on such a value crashes the entire retrieval ("can't multiply sequence by
    non-int of type float" — observed live on a peer deployment, deterministic
    for any query whose candidate set included the one malformed record).
    Shared by tree_match and retrieve.py scoring (retrieve already imports
    from this module; the reverse import would cycle).
    """
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        try:
            sys.stderr.write(
                f"[retrieve] WARN: non-numeric {field or 'field'}="
                f"{value!r} on record {rid or '?'} — scored as {default} "
                f"(g-357-49)\n")
        except Exception:
            pass
        return default

# What a tree node's capability_level rests on, read from the node as stored
# (). Nothing here is written back: the label is computed each time a
# node is read. The pairs are the level + confidence a new node is created with
# (core/config/rationale/tree-node-initial-level.md). The floor is the sample at
# which tree-accuracy-sync.py starts writing a measured accuracy into
# confidence (its --confidence-min-sample default; test_level_basis.py pins
# both to their source).
CREATION_PAIRS = (("EXPLORE", 0.30), ("CALIBRATE", 0.55))
MEASURED_SAMPLE_FLOOR = 5


def level_basis(node, key=None, fed=None):
    """Why this node holds its capability_level: one word, or None.

    None       no stored level (a presentation default is not a level).
    inherited  a level and no confidence: the state add-child leaves when it
               copies the parent's level. Nothing was verified about the node.
    measured   an accuracy with a sample at or above MEASURED_SAMPLE_FLOOR,
               and (when fed is given) a registry category that feeds this node.
    unattributed the same stored evidence as measured, but no registry category
               feeds the node any more (g-395-23): the figures came from a
               hypothesis category whose link moved or was removed, so nothing
               updates them and they must not read as measured. The stored
               figures stay as they are; only the read-time label says so.
    declared   stated by a writer, with nothing measured behind it: the
               creation value for the level and no sample at the floor (a
               seed), or REFERENCE, which names a kind of node and holds no
               confidence by design (a number would re-graduate it away).
    unknown    any other confidence with no sample at the floor: propagated
               from children or set by a writer, and the record does not say
               which.

    fed: None — no registry answer, the label is computed from the node alone
         (every read path passes a set in production; the fixture-less default
         keeps the unit surface honest).
         A set of node keys the caller has measured: the nodes a registry
         category's accuracy_node (else tree_node) names and that exist in the
         tree index — exactly the nodes tree-accuracy-sync.py can write to.
         A node key NOT in fed reads unattributed when it would otherwise
         read measured. The caller's key must be passed as `key` when the
         node dict carries none.
    """
    if not isinstance(node, dict) or not node.get("capability_level"):
        return None
    if node.get("capability_level") == "REFERENCE":
        return "declared"
    conf = node.get("confidence")
    if conf is None:
        return "inherited"
    try:
        sample = float(node.get("sample_size"))
    except (TypeError, ValueError):
        sample = 0.0
    if node.get("accuracy") is not None and sample >= MEASURED_SAMPLE_FLOOR:
        if fed is not None and key is not None and key not in fed:
            return "unattributed"
        return "measured"
    try:
        value = float(conf)
    except (TypeError, ValueError):
        return "unknown"
    level = node.get("capability_level")
    for pair_level, pair_value in CREATION_PAIRS:
        if level == pair_level and abs(value - pair_value) < 1e-9:
            return "declared"
    return "unknown"


def registry_fed_nodes(world, keys=None):
    """The node keys a registry category feeds: accuracy_node, else tree_node,
    when that node exists in the tree index (g-395-23).

    The same precedence tree-accuracy-sync.py writes through (resolve(): the
    accuracy_node when the row has one, else the tree_node), so the set this
    returns is exactly the set the sync can write an accuracy onto. A key the
    registry names but the tree index does not hold is not fed — a link to a
    missing node is a stale link, not a feed.

    None when the registry cannot be read or parsed, or is absent: a read path
    that gets None labels every node from its stored figures alone (the
    pre-g-395-23 surface), because a registry this module cannot read is not a
    reason to relabel the whole tree unattributed. The error text goes to
    stderr for the operator.
    """
    try:
        from _category_registry import TreeKeys, read, registry_path
        tree_keys = TreeKeys(world).keys if keys is None else set(keys)
        rows, state = read(registry_path(world))
        if not rows:
            # Absent or empty: no category can feed any node. Relabelling the
            # whole tree unattributed off an empty read would be fail-loud; the
            # fail-safe is None, so labels fall back to the stored figures.
            return None
    except Exception as exc:
        print(f"[tree_match] WARN: registry read failed ({exc}); "
              f"level_basis labels every node from its stored figures alone",
              file=sys.stderr)
        return None
    fed = set()
    for row in rows:
        target = row.get("accuracy_node") or row.get("tree_node")
        if target and target in tree_keys:
            fed.add(target)
    return fed


def sampled_accuracy(node):
    """Return (accuracy, n, basis) for a node's measured evidence.

    accuracy: the node's stored accuracy, or None if absent.
    n:        the node's sample_size as a float (0.0 when absent or non-numeric).
    basis:    the level_basis() label, or None.

    Convenience for call-sites that need all three without importing
    level_basis separately.
    """
    acc = node.get("accuracy") if isinstance(node, dict) else None
    try:
        n = float(node.get("sample_size")) if isinstance(node, dict) else 0.0
    except (TypeError, ValueError):
        n = 0.0
    basis = level_basis(node)
    return acc, n, basis


# MMR (Maximal Marginal Relevance) parameters (P2 #11, 2026-05-10).
# Re-ranks the top-K to favor diversity when multiple high-relevance results
# come from the same subtree (e.g., 5 siblings under one parent crowding out
# alternatives). Both terms are normalized to [0, 1] by max-relevance scaling
# before combining:
#   MMR(i) = λ * (score_i / max_score) - (1-λ) * max_j∈S path_sim(i, j)
# λ=1 → pure relevance (no diversity); λ=0 → pure diversity.
# Tuned 0.7: high-relevance items still dominate, but a top-relevance sibling
# can lose its slot to a mid-relevance different-branch alternative when the
# slot would otherwise be its 3rd or 4th sibling.
MMR_LAMBDA = 0.7


def _recency_bonus(node, cfg=None):
    """Exponential-decay recency bonus from ``last_updated``, with rehearsal-
    adaptive TAU.  Frequently-retrieved nodes (high ``retrieval_count``) get a
    longer TAU, meaning their recency bonus persists longer.

    Missing ``last_updated`` -> 0.  Future-dated entries clamped to age=0.

    M-4: TAU = clamp(base + retrieval_count / scale, base, max).
    Below ``rehearsal_neutral_below`` retrievals TAU stays at base (no
    rehearsal effect for under-retrieved nodes).

    Source field is ``last_updated`` (content freshness), NOT ``last_retrieved``
    (interest signal -- would create runaway feedback if amplified by scoring).
    ``retrieval_count`` is safe: it is a monotonic counter that scoring does not
    increment (only ``_locked_bump_jsonl`` in retrieve.py increments it, outside
    the scoring path).
    """
    lu = node.get("last_updated")
    if not lu:
        return 0.0
    try:
        d = datetime.strptime(str(lu)[:10], "%Y-%m-%d").date()
    except ValueError:
        return 0.0
    age_days = (date.today() - d).days
    if age_days < 0:
        age_days = 0

    # Rehearsal-adaptive TAU (safe_num: a non-numeric retrieval_count must not
    # crash the rc/neutral comparison below — )
    rc = safe_num(node.get("retrieval_count", 0) or 0, 0.0,
                  rid=node.get("key", ""), field="retrieval_count")
    if cfg:
        tau_base = float(cfg.get("rehearsal_tau_base", REHEARSAL_TAU_BASE))
        tau_max = float(cfg.get("rehearsal_tau_max", REHEARSAL_TAU_MAX))
        tau_scale = float(cfg.get("rehearsal_tau_scale", REHEARSAL_TAU_SCALE))
        neutral = int(cfg.get("rehearsal_neutral_below", REHEARSAL_NEUTRAL_BELOW))
    else:
        tau_base = float(REHEARSAL_TAU_BASE)
        tau_max = float(REHEARSAL_TAU_MAX)
        tau_scale = float(REHEARSAL_TAU_SCALE)
        neutral = REHEARSAL_NEUTRAL_BELOW

    if rc < neutral:
        tau = tau_base
    else:
        tau = min(tau_base + rc / tau_scale, tau_max)

    return RECENCY_MAX_BONUS * math.exp(-age_days / tau)


# ---------------------------------------------------------------------------
# Front matter parsing
# ---------------------------------------------------------------------------

def _yaml_loader():
    """libyaml's CSafeLoader when the PyYAML wheel ships it, else SafeLoader.
    Both drive the same SafeConstructor, so the parsed objects are identical —
    only the scanner differs. Measured 2026-09-03 on the live 1.75 MB tree
    index: 6.87 s -> 0.82 s (8.4x), output EQUAL; the front matter of 2,983
    node files: 4.14 s -> 0.54 s, 0 differing. Those two parses were the whole
    cold cost of a retrieval (a daemon request measured 24.4 s cold vs 4.3 s
    warm, and under own-cloud the index goes cold on every box each time any
    agent's counting retrieval rewrites it). Resolved per call, not at import,
    so a box whose PyYAML lacks libyaml — or a test that removes it — falls
    back transparently. yaml_cache.py (daemon) inlines the same expression.
    """
    return getattr(yaml, "CSafeLoader", None) or yaml.SafeLoader


def parse_front_matter(md_path):
    """Extract YAML front matter from a .md file. Returns dict or {}."""
    p = Path(md_path)
    # own-cloud read-path fix (2026-07-02): materialize an S3-only node .md on a
    # fresh box BEFORE the exists() gate. Node bodies under world/knowledge/tree/
    # are synced; on a blank cache they'd read as absent, so the concept index
    # would build from empty `entities` (degraded retrieval). Lowest-level reader
    # -> covers every caller (build_concept_index et al.). Lazy, fail-open import;
    # no-op on LocalBackend and for out-of-root paths (keystone).
    try:
        from storage_backend import get_backend
        get_backend().ensure_local(p)
    except Exception as e:
        try:  # report, never raise — see note_swallowed_backend_error ()
            from storage_backend import note_swallowed_backend_error
            note_swallowed_backend_error("ensure_local", p, e)
        except Exception:
            pass
    if not p.exists():
        return {}
    try:
        text = p.read_text(encoding="utf-8")
    except Exception:
        return {}
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        fm = yaml.load(parts[1], Loader=_yaml_loader())
        return fm if isinstance(fm, dict) else {}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Concept index from .md front matter entities
# ---------------------------------------------------------------------------

def _norm_separators(s):
    """Collapse any run of non-alphanumeric characters to a single hyphen.

    Node keys are lowercase kebab-case by framework convention, so this is
    near-identity for keys and does the real work on the QUERY side: it lets
    "test coverage illusions", "test_coverage_illusions" and
    "Test Coverage Illusions" all resolve to the key test-coverage-illusions.

    Uses the same `[a-z0-9]+` tokenizer Strategy 3 adopted on 2026-05-09, so
    the two strategies agree on what counts as a separator. Order-preserving
    by construction — this makes separators irrelevant, never token order.
    Callers must pass an already-lowercased string.
    """
    return "-".join(re.findall(r'[a-z0-9]+', s))


def _fold_ies(word):
    """Fold a plural -ies to its singular -y: probabilities -> probability.

    Strategy 3 compares words by prefix, which already equates token/tokens and
    model/models, but 'probability' is not a prefix of 'probabilities' (they part
    at the 11th letter), so a node keyed ...-probabilities was unreachable by the
    word the user would type (g-379-01 u5: the planted pack node holding the
    answer was never returned). Callers fold BOTH sides, so the two forms compare
    equal in either direction. Words of 4 letters or fewer are left alone.
    """
    return word[:-3] + "y" if word.endswith("ies") and len(word) > 4 else word


# Below this many nodes a bulk listing costs more than the HEADs it saves.
# Derived from the measurement in `_prefetch_tree_root` below: the listing is
# 3 requests / 0.9s and a HEAD is ~0.094s (135.1s / 1436), so break-even is
# ~10 nodes. 50 is a deliberate margin — every real caller passes the whole
# tree (1437 nodes), and the small-`nodes` case is `find_nodes_by_text`'s
# `leaf_only` filter, which must not pay a full-tree listing to save a handful
# of HEADs.
_PREFETCH_MIN_NODES = 50


def _node_path(virtual_path, world_root=None):
    """Resolve a VIRTUAL-prefixed tree path ("world/knowledge/tree/...").

    ``world_root`` is the per-request world: a daemon endpoint's
    ``ctx.paths.world``, or the swapped-in ``retrieve.WORLD_DIR``. When given,
    the path derives from IT -- the same ``root / virtual[6:]`` join that
    ``resolve_file_path`` performs, so the spelling `_prefetch_tree_root`
    depends on is unchanged. When omitted, fall back to the module-level
    resolver, which is correct in a fresh CLI process where ``_paths.WORLD_DIR``
    was bound from this agent's conf.

    Why the parameter exists (g-367-08): a long-lived daemon binds
    ``_paths.WORLD_DIR`` ONCE at import. A daemon that started before its
    world was configured holds None forever; one that started bound to agent A
    serves agent B's requests against A's files. Neither is visible from the
    config, which is correct on disk. The request context is the only root
    that is right per call.
    """
    if world_root is not None and virtual_path.startswith("world/"):
        return _longpath_safe(Path(world_root) / virtual_path[6:])
    return resolve_file_path(virtual_path)


def _prefetch_tree_root(node_count, world_root=None):
    """One bulk listing that warms the freshness cache for every node body the
    loop below is about to read. Optimization ONLY — never changes what a read
    returns, and never raises.

    WHY: `parse_front_matter` calls `get_backend().ensure_local(p)` per node
    (the own-cloud read-path fix, 2026-07-02). A tree walk touches each file
    ONCE, so every file misses `_refresh`'s per-file TTL cache and pays a HEAD.
    `prefetch` gets the same ETag token from a paginated listing at ~1 request
    per 1000 keys, and warms an entry only where the listing PROVES the local
    copy current (md5 == ETag) — see OwnCloudBackend.prefetch.

    MEASURED here, on this call site, cold in-process caches, live store
    (zeta, uname -r 6.8.0-137-generic, 1437 nodes / _tree.yaml
    1,486,779 B):
        without: 1436 HEAD          , 135.1s, 3036 terms
        with   : 3 LIST + 1 HEAD    ,   1.8s, 3036 terms
        -> 359x fewer requests, 75x faster, INDEX BYTE-IDENTICAL
    Verify a change here by COUNTING head_object calls, never by reading
    `stats["warmed"]`: warmed=N with N HEADs still paid is a reachable state
    that reads as total success (g-115-6671).

    PATH SPELLING IS LOAD-BEARING and is why the root is resolved through the
    same `resolve_file_path` the loop uses. `prefetch` warms
    `_cache_check[str(self._local(root / rel))]` while `_refresh` reads
    `_cache_check[str(self._local(path))]`; `_local` only adds the Windows
    long-path prefix past ~240 chars (g-115-11323), identically on both sides,
    and otherwise neither side normalizes. Both spellings here come from `resolve_file_path`, so they
    agree (measured True above). If the loop's path derivation ever changes,
    re-measure the HEAD count rather than trusting `warmed`.

    LocalBackend.prefetch is a documented no-op that walks nothing, so this
    costs a dict return on the default backend.
    """
    if node_count < _PREFETCH_MIN_NODES:
        return
    # Lazy, fail-open — same posture as parse_front_matter's ensure_local
    # below: an optimization must never break retrieval.
    try:
        from storage_backend import get_backend
        get_backend().prefetch(_node_path("world/knowledge/tree", world_root))
    except Exception as e:
        try:  # report, never raise ()
            from storage_backend import note_swallowed_backend_error
            note_swallowed_backend_error(
                "prefetch", "world/knowledge/tree", e)
        except Exception:
            pass


def build_concept_index(nodes, world_root=None):
    """Build entity-term -> [node_keys] index from .md front matter entities.

    Reads the `entities` list from each node's .md front matter.
    Returns dict mapping lowercase entity terms to lists of node keys.

    ``world_root``: the per-request world root (see ``_node_path``). Daemon
    callers MUST pass it; the CLI may omit it.
    """
    index = {}
    _prefetch_tree_root(len(nodes), world_root)
    for key, node in nodes.items():
        file_path = node.get("file")
        if not file_path:
            continue
        # `file` in _tree.yaml is VIRTUAL-prefixed ("world/knowledge/tree/...").
        # It must go through the canonical resolver: under .mind-data storage
        # WORLD_DIR is PROJECT_ROOT/.mind-data/world, so PROJECT_ROOT/world/
        # does not exist and a bare join resolved 0 of 1363 node bodies —
        # parse_front_matter's exists() gate then returned {} for every node and
        # this index built from nothing, silently disabling Strategy 4 (the only
        # token-level natural-language path into the tree). guard-132; the same
        # resolver tree.py has used all along. Do NOT reintroduce PROJECT_ROOT
        # here — the failure is silent, because an empty index and a genuinely
        # entity-less corpus produce identical output.
        md_path = _node_path(file_path, world_root)
        fm = parse_front_matter(md_path)

        # confidence/capability_level are NOT read from .md — they live
        # exclusively in _tree.yaml (split-by-nature schema). Do not re-add
        # a backfill here; it reintroduces the dual-source drift bug.
        entities = fm.get("entities", [])
        if not isinstance(entities, list):
            continue
        for entity in entities:
            term = str(entity).lower().strip()
            if term:
                index.setdefault(term, []).append(key)
    return index


# ---------------------------------------------------------------------------
# Matching engine (composable helpers)
# ---------------------------------------------------------------------------

def _match_nodes(category, nodes, entity_index, concept_index):
    """Run all 4 matching strategies for a single category.

    Returns (matched_list, matched_keys, match_channels_dict).
    matched_list: [(key, node), ...]
    match_channels_dict: {key: channel_name}
    """
    cat_lower = category.lower()
    matched = []
    matched_keys = set()
    channels = {}

    #  (2026-08-04): the exact_key test was LITERAL equality, so the
    # natural-language spelling of a node key could not earn the channel —
    # "test coverage illusions" missed the node keyed test-coverage-illusions
    # and fell through to word_prefix, costing 4.0 -> 1.5 (measured: rank #1 at
    # 6.80 vs rank #7 at 4.30 on the live tree). Natural language is the query
    # shape the framework MANDATES (code-review-protocol.md step 4 requires two
    # free-text queries), so the miss lands on the dominant caller.
    #
    # Normalizing to a common separator form resolves it the same way Strategy 3
    # was resolved on 2026-05-09 (P0 #2) — same `[a-z0-9]+` tokenizer, so the two
    # strategies now agree on what a separator is. This is deliberately ORDER-
    # PRESERVING: it makes separators irrelevant, NOT token order, so
    # "illusions coverage test" still does not match test-coverage-illusions.
    cat_norm = _norm_separators(cat_lower)

    # Strategy 1: Substring — category in key/summary/topic (bidirectional)
    for key, node in nodes.items():
        key_lower = key.lower()
        summary = str(node.get("summary", "")).lower()
        topic = str(node.get("topic", key)).lower()

        if key_lower == cat_lower or _norm_separators(key_lower) == cat_norm:
            # Exact key match (strongest)
            matched.append((key, node))
            matched_keys.add(key)
            channels[key] = "exact_key"
        elif (cat_lower in key_lower or cat_lower in summary or
              cat_lower in topic or key_lower in cat_lower):
            matched.append((key, node))
            matched_keys.add(key)
            channels[key] = "substring"

    # Strategy 2: Entity index — _tree.yaml entity_index lookup
    if cat_lower in entity_index:
        for en in entity_index[cat_lower].get("tree_nodes", []):
            if en in nodes and en not in matched_keys:
                matched.append((en, nodes[en]))
                matched_keys.add(en)
                channels[en] = "entity_index"

    # Strategy 3: Word-prefix — tokenize on word boundaries (any non-alphanumeric
    # separator: hyphen, space, underscore, slash, etc.), prefix match (min 4 chars).
    # 2026-05-09 (P0 #2 from knowledge-system audit): pre-fix used `split("-")`
    # which only split on hyphens. Space-separated multi-word queries
    # ("memory consolidation", "framework architecture") and natural-language
    # questions ("how does widget selection work") became one giant unsplit token
    # that never prefix-matched anything — those queries returned 0 tree nodes.
    # Aligned with Strategy 4's tokenizer (`re.findall`) for consistency.
    # Node KEYS are still hyphen-separated (the framework convention) so we
    # split them with the same regex — pure hyphen-split was a happy accident.
    # Both sides fold a plural -ies to -y (`_fold_ies`): probability/probabilities.
    cat_words_4 = {_fold_ies(w) for w in re.findall(r'[a-z0-9]+', cat_lower) if len(w) >= 4}
    if cat_words_4:
        for key, node in nodes.items():
            if key in matched_keys:
                continue
            key_words = {_fold_ies(w) for w in re.findall(r'[a-z0-9]+', key.lower()) if len(w) >= 4}
            if any(cw.startswith(kw) or kw.startswith(cw)
                   for cw in cat_words_4 for kw in key_words):
                matched.append((key, node))
                matched_keys.add(key)
                channels[key] = "word_prefix"

    # Strategy 4: Concept — match query tokens against .md front-matter entities
    cat_tokens = {w for w in re.findall(r'[a-z0-9]+', cat_lower) if len(w) >= 3}
    if cat_tokens:
        for term, term_nodes in concept_index.items():
            # Check if any query token matches this entity term
            hit = False
            for token in cat_tokens:
                if token == term or token.startswith(term) or term.startswith(token):
                    hit = True
                    break
            if hit:
                for nk in term_nodes:
                    if nk in nodes and nk not in matched_keys:
                        matched.append((nk, nodes[nk]))
                        matched_keys.add(nk)
                        channels[nk] = "concept"

    return matched, matched_keys, channels


def _include_siblings(matched, matched_keys, channels, nodes):
    """Add siblings of D3+ direct matches for related context.

    Only applies to direct matches (not parent/sibling-included) at depth >= 3.
    Avoids pulling all 21 L2 children of intelligence when a single L2 matches.
    """
    direct_channels = {"exact_key", "substring", "entity_index", "concept", "word_prefix"}
    sibling_keys = set()
    for key, node in list(matched):
        depth = node.get("depth", 0)
        if depth >= 3 and channels.get(key) in direct_channels:
            parent_key = node.get("parent")
            if parent_key and parent_key in nodes:
                for sibling in nodes[parent_key].get("children", []):
                    if sibling != key and sibling not in matched_keys:
                        sibling_keys.add(sibling)

    for sk in sibling_keys:
        if sk in nodes:
            matched.append((sk, nodes[sk]))
            matched_keys.add(sk)
            channels[sk] = "sibling"

    return matched, matched_keys, channels


def _include_parents(matched, matched_keys, channels, nodes):
    """Add parent nodes for context when we matched L2+ nodes."""
    parent_keys = set()
    for key, node in matched:
        parent = node.get("parent")
        if parent and parent not in matched_keys:
            parent_keys.add(parent)

    for pk in parent_keys:
        if pk in nodes:
            matched.append((pk, nodes[pk]))
            matched_keys.add(pk)
            channels[pk] = "parent"

    return matched, matched_keys, channels


def _whole_branch_expand(matched, matched_keys, channels, nodes):
    """: whole-branch inclusion — the data carries the instruction.

    A node marked `whole_branch: true` in _tree.yaml opts its subtree into
    sibling inclusion at EVERY depth, not deep-only. When a direct-channel
    match sits inside (or IS) a marked node's subtree, the marked node's
    children join the matched set on the `whole_branch` channel — the pack's
    answer nodes, whatever node inside the pack the question's words hit. The
    installer marks the pack branch nodes of born-ready vessels (provision-env
    store stage), so a pack question that hits ANY one of a pack's nodes
    returns the whole pack at shallow/medium too — the depth the agent's
    /respond default uses. Measured 2026-10-11 over the 28 tree-node exam
    tasks of the two real editions (audit-reports/g-379-01/.../u5): verbatim
    source-node reach at medium 19/28 -> 28/28, short-query 10/28 -> 23/28,
    0 removed, added sets within the depth limit.

    Direct channels only — sibling/parent/whole_branch-included nodes do not
    recursively pull more (same rule as _include_siblings). A node whose own
    key is marked carries the mark for itself: the walk starts at the match.
    No marks in the tree -> this function adds nothing (byte-identical
    retrieval for every pre-existing tree; guard-2201's additive class).
    """
    branch_for = {}
    for key, node in matched:
        if channels.get(key) not in ("exact_key", "substring", "entity_index",
                                     "concept", "word_prefix", "embedding"):
            continue
        # Cycle-safe like _path_chain / tree.py walk_ancestors: a malformed
        # parent cycle (or self-parent) must end the walk, not hang retrieval.
        anc = key
        seen = set()
        while anc is not None and anc not in seen:
            seen.add(anc)
            anc_node = nodes.get(anc)
            if anc_node is None:
                break
            if anc_node.get("whole_branch"):
                branch_for[key] = anc
                break
            anc = anc_node.get("parent")

    added = []
    for key in sorted(branch_for):
        for child in nodes[branch_for[key]].get("children", []):
            if child != branch_for[key] and child not in matched_keys and child in nodes:
                matched.append((child, nodes[child]))
                matched_keys.add(child)
                channels[child] = "whole_branch"
                added.append(child)
    return matched, matched_keys, channels, added


def _path_chain(nodes, key, max_hops=20):
    """Walk parent pointers from key to root. Returns the list of keys in
    root-first order. Cycle-safe via visited set; max_hops bounds runaway
    in malformed trees."""
    chain = []
    visited = set()
    current = key
    hops = 0
    while current and current not in visited and hops < max_hops:
        visited.add(current)
        chain.append(current)
        current = nodes.get(current, {}).get("parent")
        hops += 1
    chain.reverse()
    return chain


def _path_similarity(chain_a, chain_b):
    """Common-ancestor-prefix length / max chain length. Range [0, 1].

    Two siblings (share all ancestors except themselves) at depth 5:
        common=5, max_len=6, sim ≈ 0.83
    Cousins (different L4 parents) at depth 6:
        common=4, max_len=7, sim ≈ 0.57
    Different L1 branches:
        common=1 (root), max_len=N, sim ≈ 1/N (low)

    Pre-tokenized chains expected so callers can cache `_path_chain` per
    candidate (called O(K) times during MMR; without cache it's O(K^2)).
    """
    common = 0
    for a, b in zip(chain_a, chain_b):
        if a == b:
            common += 1
        else:
            break
    longest = max(len(chain_a), len(chain_b), 1)
    return common / longest


def _mmr_rerank(scored, all_nodes, limit, lambda_=None):
    """Re-rank a sorted-by-relevance list using normalized MMR for diversity.

    `scored` is a list of tuples whose first element is the node key and
    third element is the (relevance) score — matches both the lightweight
    `_score_and_limit` shape (key, node, score, channel) and retrieve.py's
    `_score_weight_limit` shape (key, node, effective, channel, base, util_w).
    Returns at most `limit` items in MMR-selected order.

    Normalization: each candidate's relevance is divided by max_score so
    both MMR terms live in [0, 1]. Without normalization the relevance
    term (3-7 typical) would swamp the path-similarity term (always [0, 1])
    and MMR would degenerate to pure relevance.

    No-op when len(scored) <= limit — returns the input unchanged. The
    cost path only fires when the cap actually binds.
    """
    if not scored:
        return []
    if len(scored) <= limit:
        return list(scored)
    if lambda_ is None:
        lambda_ = MMR_LAMBDA

    max_score = scored[0][2] if scored[0][2] > 0 else 1.0
    chains = {item[0]: _path_chain(all_nodes, item[0]) for item in scored}

    selected = [scored[0]]
    remaining = list(scored[1:])

    while len(selected) < limit and remaining:
        best_idx = -1
        best_mmr = -float("inf")
        for i, cand in enumerate(remaining):
            cand_key = cand[0]
            cand_score = cand[2]
            normalized_rel = cand_score / max_score
            cand_chain = chains[cand_key]
            max_sim = max(
                _path_similarity(cand_chain, chains[sel[0]])
                for sel in selected
            )
            mmr = lambda_ * normalized_rel - (1 - lambda_) * max_sim
            if mmr > best_mmr:
                best_mmr = mmr
                best_idx = i
        if best_idx < 0:
            break
        selected.append(remaining.pop(best_idx))

    return selected


def _compute_match_score(key, node, channel, cfg=None):
    """Score a matched node by match quality. Higher = more relevant.

    ``cfg`` is the optional retrieval config dict (from tree.yaml retrieval:
    section).  When provided, it is threaded to ``_recency_bonus`` for M-4
    rehearsal-adaptive TAU.  When ``None`` (lightweight lookups via
    ``_score_and_limit``), hardcoded module-level defaults are used.
    """
    score = CHANNEL_SCORES.get(channel, 0.5)

    # Depth bonus: deeper = more specific knowledge (inverted from old depth-first)
    depth = safe_num(node.get("depth", 0), 0.0, rid=key, field="depth")
    if depth >= 3:
        score += 1.5
    elif depth == 2:
        score += 1.0
    elif depth == 1:
        score += 0.3

    # Confidence (0-1 range) scaled by the retired-provenance constant
    # (: the M-5 node provenance tag had no writer and 0 of 3,055
    # nodes carried it; the uniform 0.9 multiplier was kept as CONFIDENCE_SCALE
    # so ranking is unchanged for the untagged fleet). YAML null -> Python
    # None; guard.
    # safe_num (): a non-numeric confidence (quoted string, list) was
    # `sequence * float` here — one malformed record crashed the whole query.
    # An unknown confidence (absent or null) is a case of its own and earns no
    # boost: unmeasured competence is deliberately not rewarded (guard-1033,
    # rb-3334). The number is the one the old "or 0" gave; what scoring it
    # otherwise would do to the top results was measured first
    # (world/audit-reports//readme.md).
    _conf = node.get("confidence")
    if _conf is not None:
        score += safe_num(_conf, 0.0, rid=key,
                          field="confidence") * CONFIDENCE_SCALE

    # Capability bonus (str() guard: an unhashable capability_level must cost
    # only its own bonus, not the query — same  class)
    _cl = node.get("capability_level", "")
    score += CAPABILITY_BONUS.get(_cl if isinstance(_cl, str) else str(_cl), 0)

    # Recency bonus (asymmetric -- recently-updated content gets a boost,
    # stable old content gets no penalty). See _recency_bonus.
    score += _recency_bonus(node, cfg=cfg)

    return score


def _score_and_limit(matched, channels, limit, query_text="", all_nodes=None):
    """Score all matched nodes, sort by match quality, apply limit.

    When `query_text` and `all_nodes` are both provided, augment each base
    score with a TF-IDF cosine-similarity bonus computed against the full
    `all_nodes` corpus (NOT just `matched` — IDF needs the whole corpus to
    weight tokens correctly). Callers that only need channel-based scoring
    (legacy lightweight lookups) pass neither and get identical pre-IDF
    behavior. See COSINE_BONUS_WEIGHT for the tunable.
    """
    idf_index = None
    q_vm = None
    if query_text and all_nodes:
        from tree_idf import build_index, query_vector
        idf_index = build_index(all_nodes)
        q_vm = query_vector(query_text, idf_index["idf"])

    if idf_index is not None:
        from tree_idf import cosine

    scored = []
    for key, node in matched:
        channel = channels.get(key, "parent")
        ms = _compute_match_score(key, node, channel)
        if idf_index is not None:
            d_vm = idf_index["vectors"].get(key, ({}, 0.0))
            ms += COSINE_BONUS_WEIGHT * cosine(q_vm, d_vm)
        scored.append((key, node, ms, channel))

    scored.sort(key=lambda x: -x[2])
    if all_nodes and len(scored) > limit:
        return _mmr_rerank(scored, all_nodes, limit)
    return scored[:limit]


# ---------------------------------------------------------------------------
# High-level find function (no sibling/parent inclusion)
# ---------------------------------------------------------------------------

def find_nodes(text, nodes, entity_index, top=3, leaf_only=False):
    """Find best-matching tree nodes for a text query.

    Unlike full retrieval, this does NOT include siblings/parents and does NOT
    read .md content or update retrieval counters. Designed for lightweight
    node lookup (e.g., tree-find-node.sh, tree.py read --find).

    Args:
        text: query string
        nodes: dict of node_key -> node_dict from _tree.yaml
        entity_index: entity_index dict from _tree.yaml
        top: max results to return (default 3)
        leaf_only: if True, filter to leaf nodes (empty children) before scoring

    Returns:
        list of dicts: [{key, score, file, depth, summary, node_type}, ...]
    """
    # Optionally filter to leaves
    if leaf_only:
        nodes = {k: v for k, v in nodes.items() if not v.get("children")}

    # Build concept index and run matching
    concept_index = build_concept_index(nodes)
    matched, matched_keys, channels = _match_nodes(
        text, nodes, entity_index, concept_index
    )

    # Score and limit (no sibling/parent inclusion). Pass query+nodes so the
    # cosine bonus is layered onto channel scores — see _score_and_limit.
    scored = _score_and_limit(matched, channels, top,
                              query_text=text, all_nodes=nodes)

    # Build lightweight result dicts
    results = []
    for key, node, match_score, channel in scored:
        children = node.get("children", [])
        results.append({
            "key": key,
            "score": round(match_score, 2),
            "file": node.get("file", ""),
            "depth": node.get("depth", 0),
            "summary": node.get("summary", ""),
            "node_type": node.get("node_type", "leaf" if not children else "interior"),
        })

    return results
