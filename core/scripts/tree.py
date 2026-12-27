#!/usr/bin/env python3
"""Memory tree engine for _tree.yaml mechanical operations.

The tree-*.sh store wrappers call the daemon: the live code is
mind_api/src/world/tree.py (find), tree_read.py and tree_write.py, which import
helpers from this file. For the flags the daemon does not serve (--validate,
--maintain-plan and others), tree-read.sh runs `read` here.
The LLM keeps semantic reasoning (which node best matches a category?), while
this script handles mechanical YAML parsing (get node metadata, walk ancestors,
compute paths, increment counters).
"""

import argparse
import json
import math
import os
import random
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

# : force utf-8 on stdin/stdout/stderr (covers Windows cp1252 fallback
# when callers bypass the _platform.sh PYTHONIOENCODING=utf-8 shim).
from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import PROJECT_ROOT, WORLD_DIR, META_DIR, CONFIG_DIR, resolve_file_path

REPO_ROOT = str(PROJECT_ROOT)
TREE_CONFIG = str(CONFIG_DIR / "tree.yaml")


def _tree_path() -> str:
    """The tree store path, computed at ACCESS time — never at import.

    WORLD_DIR is None on a pre-init deployment (no world configured yet), and
    the daemon imports this module via endpoints load_all() BEFORE /start can
    configure anything — the prior eager module-level `WORLD_DIR / ...` killed
    the daemon at import on a bare clone (g-367-03, measured 2026-08-21 on a
    pristine downstream clone; same class as the 2026-06-14 empty-conf incident
    in _paths.py). Failing here at USE time with a clear message preserves the
    _paths.py hard-cut defense (loud, no silent PROJECT_ROOT/world fallback)
    without taking the daemon down before /health exists.

    An explicitly-set module-level TREE_PATH wins (tests monkeypatch
    `tree.TREE_PATH`; a real setattr shadows the PEP 562 __getattr__ below,
    and this globals() check makes in-module callers honor it too).
    """
    tp = globals().get("TREE_PATH")
    if tp is not None:
        return str(tp)
    import _paths
    wd = _paths.WORLD_DIR
    if wd is None:
        raise RuntimeError(
            "world not configured (WORLD_DIR unresolved) — tree storage is "
            "unavailable until /start configures world paths (g-367-03)"
        )
    return str(wd / "knowledge" / "tree" / "_tree.yaml")


def __getattr__(name: str):
    """PEP 562: serve TREE_PATH lazily to external attribute readers."""
    if name == "TREE_PATH":
        return _tree_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Override key convention: "<config-file-stem>.<in-file-dotted-path>".
# For tree.yaml's config.decompose_threshold, the override key is
# `tree.config.decompose_threshold`. Each config file's reader filters for
# its own prefix; all others are silently ignored. See
# world/conventions/capability-routing.md and rb-302.
_OVERRIDE_FILE_PREFIX = "tree."


def _merged_config():
    """Read core/config/tree.yaml and overlay any `tree.*`-prefixed entries
    from meta/config-overrides.yaml. Resolution rule:
        "Skills resolve: meta/config-overrides.yaml[<file>.<path>] ?? core/config/<file>[<path>]"
    Entries for other configs (e.g. `aspirations.*`) are skipped. Entry values
    may be raw scalars OR dicts with a `value` field (the shape meta-set.sh
    writes — value/previous/changed_date/reason).
    """
    with open(TREE_CONFIG, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    overrides_path = META_DIR / "config-overrides.yaml"
    if not overrides_path.exists():
        return cfg
    with open(overrides_path, "r", encoding="utf-8") as f:
        override_doc = yaml.safe_load(f)
    overrides = override_doc.get("overrides", {})
    for dotted_key, entry in overrides.items():
        # File-prefix filter: only keys targeting tree.yaml apply here.
        # This is the file-scope enforcement — other configs' entries are
        # each filtered by their own reader, never by this one.
        if not dotted_key.startswith(_OVERRIDE_FILE_PREFIX):
            continue
        in_file_path = dotted_key[len(_OVERRIDE_FILE_PREFIX):]
        # Dict entries MUST have `value` — matches meta-set.sh schema
        # (value/previous/changed_date/reason). Missing `value` on a dict
        # entry is a corrupt write; raise at source, don't silently propagate.
        val = entry["value"] if isinstance(entry, dict) else entry
        parts = in_file_path.split(".")
        target = cfg
        for p in parts[:-1]:
            if not isinstance(target, dict) or p not in target:
                target = None
                break
            target = target[p]
        # CRITICAL: the `parts[-1] in target` check stops typos like
        # `tree.config.decompose_treshold` from silently creating bogus
        # parameters in the merged cfg. Do not relax it.
        if target is not None and isinstance(target, dict) and parts[-1] in target:
            target[parts[-1]] = val
    return cfg


def _config_threshold():
    """Read decompose_threshold. Source: tree.yaml + meta/config-overrides.yaml overlay.

    Missing file or key still raises — a drifted fallback (50 when config says 80)
    would silently change tree decomposition behavior. rb-215, rb-275.
    """
    return _merged_config()["config"]["decompose_threshold"]


def _config_d_max():
    """Read D_max. Source: tree.yaml + meta/config-overrides.yaml overlay."""
    return _merged_config()["config"]["D_max"]


def _config_k_max():
    """Read K_max — max children per node (the Zhong K=4 fan-out cap).

    Source: tree.yaml + meta/config-overrides.yaml overlay. Raises on missing
    key (rb-215/rb-275 anti-drift — a silent fallback would change the
    locality contract without anyone noticing)."""
    return _merged_config()["config"]["K_max"]


def _config_d_retrieval():
    """Read D_retrieval — max depth BELOW a retrieval root (the Zhong D=4 cap).

    Distinct from D_max (the absolute structural ceiling, ~20). The K=D=4
    retrieval-locality contract (g-306-13) constrains depth *below a retrieval
    entry point*, not absolute tree depth. Source: tree.yaml +
    meta/config-overrides.yaml overlay."""
    return _merged_config()["config"]["D_retrieval"]


def _config_leaf_cap():
    """Per-retrieval-subtree leaf cap, derived from K_max and D_retrieval.

    Zhong et al. (PRL 134:237402, 2025): random-tree recall saturates at
    K^(D-1) leaves under a retrieval entry point. With K_max=4, D_retrieval=4
    this is 4^3 = 64. DERIVED rather than a 4th config knob so it can never
    drift from K_max / D_retrieval (single source of truth — rb-215). An
    explicit `config.leaf_cap` overrides the derivation when present (escape
    hatch for non-default tunings)."""
    cfg = _merged_config()["config"]
    explicit = cfg.get("leaf_cap")
    if explicit is not None:
        return explicit
    return cfg["K_max"] ** (cfg["D_retrieval"] - 1)


# DO NOT INLINE THIS FORMULA. It must match utilization-feedback.py exactly.
# Inferred hits count half — manual feedback keeps authoritative weight.
# Changing this in one place without the other silently decouples the signal.
_UTILITY_RATIO_FIELDS = (
    "times_helpful",
    "times_inferred_helpful",
    "retrieval_count",
    "times_noise",
)


def _recompute_utility_ratio(node):
    rc = node.get("retrieval_count", 0)
    th = node.get("times_helpful", 0)
    tih = node.get("times_inferred_helpful", 0)
    node["utility_ratio"] = round((th + 0.5 * tih) / max(rc, 1), 4)
    # C.1 parallel field — see utilization-stats.py module docstring for the
    # canonical formula. Tree nodes don't currently track times_active / cited
    # (those are rb/guardrail-specific signals), so those terms degrade to 0
    # and v2 differs from v1 only in the +1 in the denominator (smoother for
    # newly-seeded nodes). Field stays present for consumer compatibility.
    ta = node.get("times_active", 0)
    tc = node.get("times_cited", 0)
    node["utility_ratio_v2"] = round(
        (th + 0.5 * tih + 0.25 * ta + 1.0 * tc) / max(rc + 1, 1), 4
    )


# ---------------------------------------------------------------------------
# Dedup integration (pre-create duplicate gate)
# ---------------------------------------------------------------------------

_DEDUP_MODULE = None

def _get_dedup_module():
    # Hyphenated filename (tree-dedup-check.py) blocks normal import; must use importlib.
    global _DEDUP_MODULE
    if _DEDUP_MODULE is None:
        import importlib.util
        dedup_path = Path(__file__).parent / "tree-dedup-check.py"
        spec = importlib.util.spec_from_file_location("tree_dedup_check_dyn", dedup_path)
        _DEDUP_MODULE = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_DEDUP_MODULE)
    return _DEDUP_MODULE


def _load_child_limits():
    """Read child_limits: section from core/config/tree.yaml. Cached per process."""
    global _CHILD_LIMITS_CACHE
    try:
        return _CHILD_LIMITS_CACHE
    except NameError:
        pass
    # Default flipped from "warn" to "block" in  — cap violations now
    # hard-fail unless the caller provides --accept-overflow "<justification>",
    # which writes a tree-debt entry and allows the write. Set mode: "warn" in
    # tree.yaml to restore the pre- observability-only behavior.
    cfg = {"mode": "block", "EXPLORE": 2, "CALIBRATE": 4, "EXPLOIT": 8, "MASTER": 8}
    try:
        with open(TREE_CONFIG, "r", encoding="utf-8") as f:
            file_cfg = yaml.safe_load(f) or {}
        cfg.update(file_cfg.get("child_limits", {}) or {})
    except (OSError, yaml.YAMLError):
        pass
    globals()["_CHILD_LIMITS_CACHE"] = cfg
    return cfg


def _write_tree_debt_entry(entry):
    """Append a tree-debt record to world/tree-debt.jsonl. Fail-soft: if the
    world path can't be resolved or the write fails, log and continue so a
    broken debt log never blocks a --accept-overflow acknowledgement. See
    g-115-30 for the introduction of this store; reflect-maintain will consume
    it once its tree-debt loader lands (see spawned follow-up goal)."""
    try:
        if WORLD_DIR is None:
            print("[tree-debt] WORLD_DIR unset — skipping debt entry write",
                  file=sys.stderr)
            return
        debt_path = os.path.join(str(WORLD_DIR), "tree-debt.jsonl")
        # Locked append: takes the lock, snapshots history, and registers an
        # audit-trail row — as the sibling store tree-maintenance-log.jsonl
        # already does. A bare open(...,"a") never enters the backend
        # read-modify-write cycle, so this merge-protected store's handler
        # cannot reconcile a write it never saw, and under own-cloud the row
        # lives only in the local read-through mirror (). Every
        # debt_entry value is a str or int at the sole call site, so dropping
        # the old json.dumps(default=str) loses nothing.
        from _fileops import locked_append_jsonl
        locked_append_jsonl(debt_path, entry)
    except Exception as e:
        print(f"[tree-debt] debt write failed ({e}) — accept-overflow honored anyway",
              file=sys.stderr)


def _enforce_child_limit(parent_key, parent_node, no_limit=False,
                         accept_overflow=None, context="add-child"):
    """Phase 3 of cognitive-core curation plan. Cap children per parent by the
    parent's capability_level so early-stage parents are forced to deepen
    existing children before widening. As of g-115-30 the default mode is
    `block` — cap violations exit 6 unless the caller provides
    accept_overflow="<justification>", which writes a tree-debt entry and
    allows the write. Set mode: "warn" in tree.yaml to restore the
    pre-g-115-30 observability-only behavior.

    Bypass with no_limit=True for trusted batch ops / maintenance (skips the
    gate entirely — no warning, no debt entry)."""
    if no_limit:
        return
    cfg = _load_child_limits()
    mode = str(cfg.get("mode", "block")).lower()
    if mode == "off":
        return
    level = (parent_node.get("capability_level") or "CALIBRATE").upper()
    limit = cfg.get(level)
    if not isinstance(limit, int) or limit <= 0:
        return
    current = parent_node.get("child_count")
    if not isinstance(current, int):
        current = len(parent_node.get("children", []) or [])
    if current < limit:
        return
    msg = {
        "context": context,
        "parent": parent_key,
        "capability_level": level,
        "limit": limit,
        "current": current,
        "recommendation": "MERGE or DISTILL an existing child first, or update-in-place",
    }
    # Justified overflow: write debt entry, log, and allow the write.
    if accept_overflow:
        debt_entry = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "parent": parent_key,
            "capability_level": level,
            "limit": limit,
            "current": current,
            "context": context,
            "justification": str(accept_overflow),
            "source_agent": os.environ.get("MIND_AGENT", "") or "",
        }
        _write_tree_debt_entry(debt_entry)
        print(f"[child-limit] ACCEPT-OVERFLOW: parent '{parent_key}' at cap "
              f"({level}: {current}/{limit}) — debt entry written; "
              f"justification: {accept_overflow}",
              file=sys.stderr)
        return
    if mode == "block":
        print(json.dumps({"child_limit_reject": msg}, indent=2, ensure_ascii=False), file=sys.stderr)
        sys.exit(6)
    # warn mode (legacy): log + allow.
    print(f"[child-limit] WARN: parent '{parent_key}' at cap "
          f"({level}: {current}/{limit}) — {msg['recommendation']}",
          file=sys.stderr)


def _enforce_dedup(parent_key, child_key, summary, tree_dict, no_dedup=False, context="add-child"):
    """Run dedup gate; exits process with dedup's exit_code on reject.

    Fail-open: a dedup crash must never block the write path. The gate is a
    curation helper, not a correctness check — the tree's bigger problem is
    breadth-without-depth, so a broken gate defaults to the pre-gate behaviour
    (accept) with a logged warning so the regression is visible.
    Honors the --no-dedup bypass.
    """
    if no_dedup:
        return
    try:
        result = _get_dedup_module().check_dedup(parent_key, child_key, summary or "", tree=tree_dict)
    except Exception as e:
        print(f"[dedup] disabled this call ({e})", file=sys.stderr)
        return
    action = result.get("action")
    if action == "reject":
        print(json.dumps({"dedup_reject": result, "context": context}, indent=2, ensure_ascii=False), file=sys.stderr)
        sys.exit(result.get("exit_code", 3))
    if action == "error":
        print(f"[dedup] internal error, accepting: {result}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Helpers: file I/O
# ---------------------------------------------------------------------------

def read_tree():
    """Parse _tree.yaml and return the full dict."""
    if not os.path.exists(_tree_path()):
        print("Tree file not found: " + _tree_path(), file=sys.stderr)
        sys.exit(1)
    with open(_tree_path(), "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict) or "nodes" not in data:
        print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
        sys.exit(1)
    return data


def safe_read_tree():
    """Library variant of read_tree: returns None on missing/invalid tree
    instead of sys.exit. For fail-open analyzers (l1-skew-check,
    l1-emergence-detector) where missing tree is "no signal," not a CLI
    error. CLI commands keep using read_tree() for the loud-fail behavior."""
    try:
        if not os.path.exists(_tree_path()):
            return None
        with open(_tree_path(), "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if not isinstance(data, dict) or "nodes" not in data:
            return None
        return data
    except (OSError, yaml.YAMLError):
        return None


def write_tree(data):
    """Atomic write with locking, history, and sort_keys=False to preserve key order."""
    from _fileops import acquire_lock, release_lock, save_history, append_changelog, resolve_base_dir, _agent_name
    data["last_updated"] = date.today().isoformat()
    path = Path(_tree_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    base_dir = resolve_base_dir(path)
    lock_path = path.with_suffix(".lock")
    acquire_lock(lock_path)
    try:
        agent = _agent_name()
        # : fold any spooled retrieval-counter deltas into THIS write.
        # This is the structural funnel every tree op routes through, and it is
        # already paying a whole-object PUT on an own-cloud box — so draining
        # here costs nothing extra, which is the entire reason the retrieval
        # bump can stop taking a 1.84 MB PUT of its own per retrieval.
        # Inside the lock, before the dump, so the fold lands in the same PUT.
        # Fail-open by construction: an unavailable helper or an empty spool
        # leaves `data` untouched and the write proceeds exactly as before.
        _spool_deltas = {}
        try:
            import _tree_retrieval_spool as _trs
            _spool_deltas = _trs.take_for_flush(path)
            if _spool_deltas:
                _trs.apply_pending(data, _spool_deltas)
        except Exception as _exc:  # noqa: BLE001 - never block a structural write
            print("[write_tree] retrieval-spool flush skipped: {}".format(_exc),
                  file=sys.stderr)
            _spool_deltas = {}
        if base_dir:
            save_history(path, base_dir, agent)
        max_retries = 5
        for attempt in range(max_retries):
            try:
                tmp = str(path) + ".tmp"
                with open(tmp, "w", encoding="utf-8", newline="") as f:
                    # : the SAME parameters as _fileops.locked_modify_yaml and
                    # the daemon's _write_tree_locked, which every other writer of this
                    # index goes through. This call used to emit flow style at width 200;
                    # the next routine write then restyled ~20k lines of the live index.
                    # tests/test_tree_index_style_parity.py pins the parity.
                    yaml.dump(data, f, Dumper=yaml.CSafeDumper,
                              default_flow_style=False, allow_unicode=True,
                              sort_keys=False)
                os.replace(tmp, _tree_path())
                break
            except (PermissionError, OSError) as e:
                if attempt == max_retries - 1:
                    raise
                wait = 0.05 * (2 ** attempt) + random.uniform(0, 0.1)
                print("write_tree retry {}/{}: {} (waiting {:.2f}s)".format(
                    attempt + 1, max_retries, e, wait), file=sys.stderr)
                time.sleep(wait)
        if base_dir:
            append_changelog(base_dir, agent, path, "edit")
        # : retire the drained residue ONLY now — the dump above has
        # landed, so those deltas are durable in the index. Doing this before
        # the write and then crashing would lose them outright; doing it after
        # can at worst double-count on a crash in this window, and a
        # double-counted advisory retrieval counter is strictly less harmful
        # than a lost one (guard-731 reads that counter to decide retirement).
        if _spool_deltas:
            try:
                import _tree_retrieval_spool as _trs
                _trs.commit_flush(path, data.get("last_updated"))
            except Exception as _exc:  # noqa: BLE001
                print("[write_tree] retrieval-spool commit skipped: {} — "
                      "residue stays readable via pending_deltas".format(_exc),
                      file=sys.stderr)
    finally:
        release_lock(lock_path)


# --- PROGRESSION calibration stamp () ------------------------------
# _PROGRESSION_STAMP_FIELDS MUST match coordination_merge._TREE_PROGRESSION_FIELDS
# (the merge-side SSOT for which node fields are PROGRESSION-class). Any writer
# that changes one of these MUST call _stamp_progression(node): the own-cloud
# _tree.yaml reconcile keys the PROGRESSION LWW on progression_updated_at, which
# advances on a calibration edit — last_updated deliberately does NOT (
# keeps it tracking .md article freshness). Without the stamp, own-cloud merges
# hit _merge_field_progression's never-regress tiebreak and silently revert
# data-derived DOWNGRADES to the stale-higher value (; rb-3823,
# guard-1170). The merge falls back to last_updated when the stamp is absent, so
# un-migrated nodes behave exactly as before (backfill-safe).
_PROGRESSION_STAMP_FIELDS = ("confidence", "capability_level", "domain_confidence")


def _stamp_progression(node):
    """Bump the PROGRESSION calibration stamp on a node (). Call from
    any writer that changes a _PROGRESSION_STAMP_FIELDS value. Date-granular
    (matches last_updated) so CLI and daemon writes stay byte-identical for the
    byte-compat parity tests; day resolution suffices because same-day cross-box
    recalibration derives from the same shared pipeline data (no real conflict),
    while the common one-box-calibrates case advances the date past the stale
    peer's older stamp."""
    node["progression_updated_at"] = date.today().isoformat()


# --- CALIBRATION stamp () ------------------------------------------
# _CALIBRATION_STAMP_FIELDS MUST match coordination_merge._TREE_CALIBRATION_FIELDS
# (the merge-side SSOT). Same contract as the PROGRESSION pair above and a
# DELIBERATELY SEPARATE stamp, not a reuse of progression_updated_at: one selector
# key serving two field groups with different write triggers is unsound
# (guard-3358) -- an accuracy-only edit would advance the PROGRESSION LWW key and
# let an UNCHANGED confidence beat a peer's genuine earlier confidence edit.
# Without this stamp `accuracy` fell to the merge's BASE class, which rides
# last_updated -- a field  deliberately does NOT advance on a field poke
# -- so an accuracy-only write was STRUCTURALLY unable to win and reverted one
# read_tree cycle later, forever ( measured the chain; guard-1153,
# guard-1170).
_CALIBRATION_STAMP_FIELDS = ("accuracy",)


def _stamp_calibration(node):
    """Bump the CALIBRATION stamp on a node (). Call from any writer
    that changes a _CALIBRATION_STAMP_FIELDS value. Date-granular to match
    _stamp_progression (CLI/daemon byte-compat parity). Unlike PROGRESSION, the
    merge's same-day tie does NOT fall to never-regress -- it breaks on
    sample_size -- because a data-derived accuracy DOWNGRADE is the normal result
    of recomputing over a grown corpus and must land."""
    node["calibration_updated_at"] = date.today().isoformat()


# --- BASE-class per-field amendment stamp () -----------------------
# Written as the COMPLEMENT of the named classes on purpose. coordination_merge.
# _classify_tree_field is a TOTAL function defaulting to BASE, so BASE is
# "everything not otherwise named" and cannot be enumerated; listing the named
# classes is the only form that stays correct when a BASE field is added later
# (it gets a stamp automatically -- the safe direction).
# _NON_BASE_STAMP_FIELDS MUST match the union of coordination_merge's
# _TREE_MAX_FIELDS + _TREE_NEWER_FIELDS + _TREE_PROGRESSION_FIELDS +
# _TREE_CALIBRATION_FIELDS + _TREE_STRUCTURAL_FIELDS (the merge-side SSOT).
# Drift here is low-consequence in BOTH directions, which is why a complement is
# safe: an over-inclusive entry only withholds a stamp the merge would not have
# read, and an under-inclusive one only writes a stamp the merge ignores (it
# consults amended_fields ONLY for fields whose class is BASE).
_NON_BASE_STAMP_FIELDS = (
    "retrieval_count", "times_helpful", "times_noise",
    "times_inferred_helpful", "sample_size",
    "last_retrieved", "last_updated", "last_relevant_at",
    "progression_updated_at", "calibration_updated_at",
    "confidence", "capability_level", "domain_confidence",
    "accuracy",
    "children", "parent", "depth", "child_count", "node_type",
)


def _stamp_amendment(node, field):
    """Record WHEN this BASE-class field was written, PER FIELD ().

    Without it every BASE field rides the newer-last_updated LWW base, and
    last_updated is DATE-granular by design (g-001-67; g-115-1683 does not bump
    it on a field poke) -- so two same-day edits tie and _order_by_ts falls to a
    LEXICOGRAPHIC content tiebreak whose winner is a stable FIXED POINT. The edit
    then loses every merge cycle forever, and retrying can never win.

    SECOND-GRANULAR, deliberately UNLIKE _stamp_progression / _stamp_calibration
    above. Those are date-granular so CLI and daemon writes stay byte-identical
    for the parity tests; copying that granularity HERE would reproduce the exact
    tie this stamp exists to break. Second granularity is also already the
    amended_fields convention on the rb / guardrail / pattern-signature handlers
    that share this machinery ("2026-07-28T10:00:00"). The parity cost is real
    and is paid in the test rather than in the data: see
    mind_api/tests/test_runtime_tree_write.py, which compares the two writers'
    output with the stamp VALUES normalized and their KEY SETS still compared --
    so a writer that stops stamping still fails parity (the g-115-2422 shape,
    where the CLI dropped a stamp and the daemon kept it for 19 days).

    PER FIELD, never a node-level scalar: guard-1153 addition (1). A node-level
    stamp is the same-mutation timestamp for exactly ONE field and a FOREIGN one
    for every other BASE field on the node, so it degrades to
    newer-write-wins-everything and discards concurrent amendments (g-115-3690).

    Keys are sorted on the way out to match _merge_stamp_map's sorted output, so
    a merged node and a freshly-written one order this nested map identically
    (g-115-5287: insertion order reaches the emitted bytes).
    """
    if field in _NON_BASE_STAMP_FIELDS:
        return
    stamps = node.get("amended_fields")
    if not isinstance(stamps, dict):
        stamps = {}
    stamps[field] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    node["amended_fields"] = {k: stamps[k] for k in sorted(stamps)}


# ---------------------------------------------------------------------------
# Helpers: node operations
# ---------------------------------------------------------------------------

def apply_defaults(node):
    """Fill missing fields with defaults. Returns a new dict (does not mutate).

    Read-safe: never sets time-dependent fields (`last_updated`,
    `last_retrieved`). Those are persisted only by write paths so reading a
    legacy node twice doesn't return two different "today" values. Backfill
    of those fields is a separate one-shot concern (see
    backfill-tree-node-fields.py).

    `capability_level` defaults to "EXPLORE" — the lowest level, contributes
    zero capability bonus to scoring. Safe presentation-layer default;
    legacy nodes stay missing on disk.
    """
    out = dict(node)
    if "article_count" not in out:
        out["article_count"] = 0
    if "growth_state" not in out:
        out["growth_state"] = "stable"
    children = out.get("children", [])
    if "node_type" not in out:
        out["node_type"] = "interior" if children else "leaf"
    if "capability_level" not in out:
        out["capability_level"] = "EXPLORE"
    # Utility tracking fields
    if "retrieval_count" not in out:
        out["retrieval_count"] = 0
    if "times_helpful" not in out:
        out["times_helpful"] = 0
    if "times_noise" not in out:
        out["times_noise"] = 0
    if "utility_ratio" not in out:
        out["utility_ratio"] = 0.0
    # poignancy (, BRD Gap 1a): optional 1-10 importance rating, null
    # when unset. Null-safe — retrieve scoring treats None as neutral. Read-safe
    # default (no disk write): legacy nodes present poignancy=None in-memory
    # without rewriting the file, matching capability_level's defaulting above.
    if "poignancy" not in out:
        out["poignancy"] = None
    # last_relevant_at (, D2 cluster-archival): optional ISO date marking
    # demonstrated relevance, null when unset. Read-safe default (no disk write):
    # null is treated as `last_updated` by the archival sweep's effective_relevance
    # (back-filled to a concrete date only by the write path — tree-archive.sh
    # scan/apply or `tree-update.sh --set last_relevant_at`). Single-writer: only
    # the tree-archival lane writes it. See d2-cluster-archival-design.md §2/§4,
    # guard-155/rb-254 (single-writer tree-maintenance state).
    if "last_relevant_at" not in out:
        out["last_relevant_at"] = None
    # valid_from / valid_to (, BRD Gap 5): optional bi-temporal validity
    # interval on a tree-node front matter. Read-safe null defaults (no disk
    # write), matching poignancy / last_relevant_at above — legacy nodes present
    # valid_from=valid_to=None in-memory without rewriting the file. The
    # falsification / migration write paths set concrete values. Mirror of the
    # daemon _apply_defaults in mind_api/src/world/tree_write.py (byte-compat
    # parity test asserts identical ordered keys).
    if "valid_from" not in out:
        out["valid_from"] = None
    if "valid_to" not in out:
        out["valid_to"] = None
    return out


def get_node(tree, key):
    """Get a node by key or exit with error."""
    nodes = tree.get("nodes", {})
    if key not in nodes:
        print("Node not found: " + key, file=sys.stderr)
        sys.exit(1)
    return nodes[key]


def walk_ancestors(tree, key):
    """Follow parent pointers from key up to root. Returns list of dicts
    [{key, file, depth}, ...] from the starting node to root.
    Detects cycles."""
    nodes = tree.get("nodes", {})
    if key not in nodes:
        print("Node not found: " + key, file=sys.stderr)
        sys.exit(1)

    result = []
    visited = set()
    current = key
    while current is not None:
        if current in visited:
            print("Cycle detected at node: " + current, file=sys.stderr)
            sys.exit(1)
        visited.add(current)
        if current not in nodes:
            print("Broken parent chain: node '" + current + "' not found", file=sys.stderr)
            sys.exit(1)
        node = nodes[current]
        result.append({
            "key": current,
            "file": node.get("file", ""),
            "depth": node.get("depth", 0),
        })
        current = node.get("parent")
    return result


def normalize_virtual_path(raw_path):
    """Normalize a file path to canonical virtual form (world/knowledge/tree/...md).

    Handles backslashes, double slashes, and absolute paths. Ensures all paths
    stored in _tree.yaml use the virtual world/ or meta/ prefix with forward slashes.
    """
    if not raw_path:
        return raw_path
    # Forward slashes only
    path = raw_path.replace("\\", "/")
    # Collapse repeated slashes
    while "//" in path:
        path = path.replace("//", "/")
    # Strip trailing slash
    path = path.rstrip("/")
    # Strip absolute WORLD_DIR prefix → world/
    world_str = str(WORLD_DIR).replace("\\", "/").rstrip("/")
    if path.startswith(world_str + "/"):
        path = "world/" + path[len(world_str) + 1:]
    elif path.lower().startswith(world_str.lower() + "/"):
        # Case-insensitive match (Windows drive letters)
        path = "world/" + path[len(world_str) + 1:]
    # Strip absolute META_DIR prefix → meta/
    meta_str = str(META_DIR).replace("\\", "/").rstrip("/")
    if path.startswith(meta_str + "/"):
        path = "meta/" + path[len(meta_str) + 1:]
    elif path.lower().startswith(meta_str.lower() + "/"):
        path = "meta/" + path[len(meta_str) + 1:]
    # Bare knowledge/ path without world/ prefix
    if path.startswith("knowledge/"):
        path = "world/" + path
    # Bare tree-subcategory path (e.g. "intelligence/foo.md") — prepend
    # world/knowledge/tree/. This is THE canonicalization point for tree
    # node paths; resolve_file_path in _paths.py has no symmetric fallback
    # and will route any non-prefixed path through PROJECT_ROOT.
    if path.endswith(".md") and not (
        path.startswith("world/") or path.startswith("meta/")
    ):
        path = "world/knowledge/tree/" + path
    return path


def resolve_node_path(raw_path):
    """Resolve a CLI `--node-path` argument to an absolute tree-node file.

    Accepts every form callers actually pass: an absolute path (returned as
    is), a repo-relative path that exists under PROJECT_ROOT (the legacy
    layout, kept so nothing that resolved before stops resolving), and the
    two forms that used to FAIL on an external world — the virtual
    `world/knowledge/tree/<cat>/<node>.md` and the bare tree-relative
    `<cat>/<node>.md` — which go through normalize_virtual_path (THE
    canonicalization point) and then resolve_file_path (world/ → WORLD_DIR).
    Measured 2026-09-03 on a downstream deployment: decision-rules-append.py
    joined the bare form to PROJECT_ROOT and the reducer spent ~10 minutes
    of state-update discovering that. Does not check existence: the caller
    owns the error message.
    """
    p = Path(raw_path)
    if p.is_absolute():
        return p
    legacy = PROJECT_ROOT / p
    if legacy.exists():
        return legacy
    return resolve_file_path(normalize_virtual_path(str(raw_path)))


def compute_child_path(parent_file, child_slug):
    """Compute the file path for a new child node.
    Strip .md from parent, use as directory, append {slug}.md.
    Uses string manipulation to preserve forward slashes."""
    if parent_file.endswith(".md"):
        parent_dir = parent_file[:-3]
    else:
        parent_dir = parent_file
    return normalize_virtual_path(parent_dir + "/" + child_slug + ".md")


def warn_if_body_absent(node_key, file_field, context):
    """: loud-warn (NEVER refuse) when a registration/enrichment
    touches a node whose `file:` has no body on the LOCAL mirror.

    Advisory-only by deliberate choice (guard-1562 enumeration): the canonical
    /tree add flow authors the body BEFORE registering, so this stays silent
    there; register-then-author producers (batch decompose, reflect-tree-update)
    get one stderr line at the exact moment a bodiless registration happens —
    the desync class's only at-write signal (3 of 1298 nodes measured bodiless,
    so a fired warn is rare and high-precision). Fail-closed was rejected: 8+
    non-SKILL callers legitimately register before authoring, and refusing
    would break them all.

    LOCAL-mirror check by design: under own-cloud read-through a body can exist
    in the store of record without ever being pulled here, so the wording names
    the local mirror and points at tree-body-presence-audit.py (g-115-2658) for
    the store-of-record verdict. stderr only — stdout JSON is unchanged.
    Fail-open: observability must never block a tree write."""
    try:
        if not file_field:
            return
        p = str(file_field).replace("\\", "/")
        if p.startswith("world/"):
            abs_p = os.path.join(str(WORLD_DIR), p[len("world/"):])
        elif p.startswith("meta/"):
            abs_p = os.path.join(str(META_DIR), p[len("meta/"):])
        else:
            abs_p = os.path.join(str(PROJECT_ROOT), p)
        if not os.path.exists(abs_p):
            print(
                "WARNING [body-presence g-115-4140] {}: node '{}' registered/"
                "enriched with file '{}' but no body exists on the LOCAL "
                "mirror. Author the body now, or verify against the store of "
                "record via tree-body-presence-audit.py.".format(
                    context, node_key, file_field),
                file=sys.stderr,
            )
            return True
    except Exception:
        pass
    return False


# : the front-matter date reader is shared with the daemon writer
# (mind_api/src/world/tree_write.py _apply_add_child) and the drift audit.
from _tree_fm_date import registration_last_updated as _registration_last_updated  # noqa: E402


def registered_node_last_updated(file_field):
    """The index `last_updated` for a node being registered by add-child.

    The node's own front-matter date when its file is already on disk (the
    single source of truth, g-001-67), else today. A file written earlier and
    registered later otherwise reads index-AHEAD for good: last_updated is a
    NEWER-wins merge field, so no backward repair survives a peer merge
    (rb-7277). Mirrored by tree_write._apply_add_child; both read the date
    through _tree_fm_date. Fail-open: an unreadable date means today.
    """
    md = None
    try:
        p = str(file_field or "").replace("\\", "/")
        if p.startswith("world/"):
            md = Path(WORLD_DIR) / p[len("world/"):]
    except Exception:
        md = None
    return _registration_last_updated(date.today().isoformat(), md_path=md)


def get_all_leaves(tree):
    """Return all leaf nodes (empty children list)."""
    nodes = tree.get("nodes", {})
    leaves = []
    for key, node in nodes.items():
        children = node.get("children", [])
        if not children:
            out = apply_defaults(node)
            out["key"] = key
            leaves.append(out)
    return leaves


def get_leaves_under(tree, key):
    """DFS from key, return all leaf descendants (including key itself if leaf)."""
    nodes = tree.get("nodes", {})
    if key not in nodes:
        print("Node not found: " + key, file=sys.stderr)
        sys.exit(1)

    result = []
    stack = [key]
    visited = set()
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        if current not in nodes:
            continue
        node = nodes[current]
        children = node.get("children", [])
        if not children:
            out = apply_defaults(node)
            out["key"] = current
            result.append(out)
        else:
            for child in reversed(children):
                stack.append(child)
    return result


def _active_sections(abs_path):
    """(content or None, sections_found) for one node file: its ## Decision Rules
    and ## Verified Values sections. An unreadable file raises (OSError,
    UnicodeDecodeError); callers decide what that means."""
    with open(abs_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    active_prefixes = ("## Decision Rules", "## Verified Values")
    result_lines = []
    sections_found = []
    in_active = False
    # Front matter: exactly two --- delimiters at the start. After the second,
    # stop checking for --- entirely so body horizontal rules don't misfire.
    fm_count = 0
    past_front_matter = False

    for line in lines:
        stripped = line.rstrip()
        if not past_front_matter and stripped == "---":
            fm_count += 1
            if fm_count >= 2:
                past_front_matter = True
            continue
        if not past_front_matter:
            continue
        if stripped.startswith("## "):
            if any(stripped.startswith(p) for p in active_prefixes):
                in_active = True
                sections_found.append(stripped)
                result_lines.append(line)
            else:
                in_active = False
        elif in_active:
            result_lines.append(line)

    content = "".join(result_lines).strip() if result_lines else None
    return content, sections_found


def get_active_content(tree, key):
    """Return only ## Decision Rules and ## Verified Values sections from node .md file."""
    node = get_node(tree, key)
    file_path = node.get("file", "")
    if not file_path:
        return {"key": key, "active_content": None, "sections_found": []}
    abs_path = str(resolve_file_path(file_path))
    if not os.path.exists(abs_path):
        return {"key": key, "active_content": None, "sections_found": []}
    content, sections_found = _active_sections(abs_path)
    return {"key": key, "active_content": content, "sections_found": sections_found}


def get_active_content_rows(tree, keys):
    """One row per key, in order: --active-content k1,k2,... (item 451).

    A readable node is {key, file, active_content, sections_found}, the same
    reader as the single-key form, with active_content null when the file has
    neither section. A node that could not be read is {key, error[, file]}
    and never carries active_content, so an unread node is never taken for a
    node with no active sections: node_not_found, no_file (no `file` field),
    file_missing, or "unreadable: <reason>". One bad key never stops the rest.
    """
    nodes = tree.get("nodes", {})
    rows = []
    for key in keys:
        if key not in nodes:
            rows.append({"key": key, "error": "node_not_found"})
            continue
        file_path = nodes[key].get("file", "")
        if not file_path:
            rows.append({"key": key, "error": "no_file"})
            continue
        abs_path = str(resolve_file_path(file_path))
        if not os.path.exists(abs_path):
            rows.append({"key": key, "file": file_path, "error": "file_missing"})
            continue
        try:
            content, sections_found = _active_sections(abs_path)
        except (OSError, UnicodeDecodeError) as e:
            rows.append({"key": key, "file": file_path,
                         "error": "unreadable: %s: %s" % (type(e).__name__, e)})
            continue
        rows.append({"key": key, "file": file_path, "active_content": content,
                     "sections_found": sections_found})
    return rows


def _cmd_active_content_rows(tree, value):
    """--active-content with a comma: a JSON list, one row per key (stripped,
    empties dropped, first occurrence kept, as tree-retrieval-bump.sh --keys).
    Exit 1 after printing every row when any row is an error row; exit 2 when
    the value names no key."""
    keys = []
    for part in value.split(","):
        k = part.strip()
        if k and k not in keys:
            keys.append(k)
    if not keys:
        print("--active-content: no node key in %r" % value, file=sys.stderr)
        sys.exit(2)
    rows = get_active_content_rows(tree, keys)
    print(json.dumps(rows, indent=2, ensure_ascii=False))
    failed = [r for r in rows if "error" in r]
    if failed:
        print("--active-content: %d of %d keys not read: %s" % (
            len(failed), len(rows),
            ", ".join("%s (%s)" % (r["key"], r["error"]) for r in failed)),
            file=sys.stderr)
        sys.exit(1)


# Chars-per-token for DENSE TECHNICAL MARKDOWN — the content class of every
# knowledge-tree node (code fences, paths, ids, heavy punctuation). NOT the
# ~4.0 that holds for English prose: BPE splits far more aggressively here.
#
# MEASURED 2026-07-27..30 ( alpha, re-verified  echo) against
# exact token counts from Read-tool truncation notices:
#     product-world-model.md             67730 chars / 29270 tok = 2.31
#     framework-guardrails-and-gates.md  65407 chars / 26882 tok = 2.43
# Corroborated independently by a word/punctuation-run count on the one file whose
# bytes were unchanged between measurements: 18254 runs x 1.60 = 29206 vs 29270
# measured (0.2% off). The other file had GROWN 65407->70457 chars in the interim,
# so dividing its CURRENT chars by the OLD token count yields a spurious 2.62 —
# re-measure both halves of a ratio, or not at all.
#
# The top of the band is higher than that pair shows (). Readings of
# ID-dense markdown, quoted from the self-front-matter-hygiene rationale (not
# re-measured here): 2.48 (99564 B / 40171 tok), 2.51 (77690 B / 30937 tok) and
# 2.610 (a 62336 B self.md). A tree node of about 62900 B (est 27345, as filed)
# also came back WHOLE from one Read, confirmed six times, so its ratio is at
# least 2.52. The band that bounds this constant is therefore 2.31-2.61, and 2.61
# is its top.
#
# Deliberately the LOW end of the measured range: est_tokens = chars / RATIO, so a
# SMALLER divisor yields a LARGER estimate and the guard fires EARLIER. Erring high
# is the fail-safe direction (rb-2077: a node past the Read cap returns a TRUNCATED
# read, which does not satisfy the read-before-edit gate, and the bounded-Read
# workaround is only discoverable after burning the round-trip). A slightly early
# crit3 costs a non-destructive archive+keep-newest rollup; a late one costs an
# agent a silent failed edit.
#
# The prior value (4) underestimated by ~1.7x, ALWAYS in the flattering direction:
# it scored 5 over-cap nodes as "HEALTHY" and put crit3's 80% proactive trigger at
# ~135% of real cap, inverting the headroom it exists to provide.
CHARS_PER_TOKEN = 2.3

# READ-SITE CAVEAT (, rb-5894 / guard-2006). The bias above is what makes
# this constant correct as a GUARD, and it is what makes its output wrong as a
# MEASUREMENT. Because 2.3 is the low end of 2.31-2.61, est_tokens runs high by up
# to ~13.5%, so a node reported at 100-113% of cap may be UNDER it in reality — the
# verdict flips inside the estimator's own uncertainty band.
#
# That is harmless for crit3 (an early distill is a non-destructive rollup, per the
# note above). It is NOT harmless for any consumer that turns "over cap" into a work
# list: structural surgery on an already-under-cap node fragments coherent content
# and buys nothing. Measured 2026-07-30 — of 11 nodes a census flagged as over cap,
# 3 (at 101%, 103%, 106%) flip to under cap at 2.43.
#
# So a consumer acting on cap violations must either re-measure with a real
# tokenizer, or restrict itself to the bias-INDEPENDENT range where even the most
# favourable ratio still exceeds the cap:
#
#     chars >= 25000 * 2.61  ->  65_250     (~113% of cap at 2.3)
#
# Nodes between 25000*2.3 (57_500) and 65_250 chars are UNKNOWN, not over.

# A heading is an append-grown section marker when it carries a goal id
# (`##  — ...`) or an ISO date (`## Refresh 2026-06-21`). Keyed on the
# STAMP, not on the word "refresh": measured 2026-07-30, the three most
# append-grown nodes in this tree (directive-lane-series 19 sections, arc-agi-3
# 27, env-agnostic-exploration-primitives 23) name their sections by GOAL ID and
# so scored refresh_sections 0-2 against a >=3 bar — invisible to the very
# detector built to catch them. Precision holds on the same measurement for
# framework-guardrails-and-gates (0) and test-coverage-illusions (0).
#
# product-world-model USED TO BE CITED HERE as a third precision example ("1").
# It was a FALSE NEGATIVE offered as proof of accuracy, which is the worst kind
# of citation: it is what persuades the next reader to trust the number instead
# of re-measuring. That node delimits every refresh block with a line-start BOLD
# run, not a heading, so the heading-only scan saw 1 — and the one it saw was
# `## Refresh-Log Retention Policy`, the policy ABOUT the log rather than any
# refresh block. Composed entirely of a false positive while missing every true
# one. (; found by .)
#
# HENCE THE BOLD ARM BELOW. A section marker is counted whether it is delimited
# by a heading or by a line-start bold run — the delimiter is a formatting
# accident, the STAMP is the signal, and both arms apply the identical test.
# Re-measured over the whole live tree 2026-09-07 (3,065 nodes, alpha):
# 366 nodes scored append_grown under heading-only, 423 under heading+bold, so
# 57 nodes move; ZERO of them are over the read cap today, which is why this is
# a latent-correctness fix and not a behaviour change. Precision on the two
# surviving cited negatives holds under the new predicate (both score 2, still
# under the >=3 bar). Nodes flipping on the bold arm ALONE (>=3 bold, <3
# headings): 10.
_APPEND_SECTION_STAMP = re.compile(r"g-\d+-\d+|\d{4}-\d{2}-\d{2}")

#: A line-start bold run used as a section delimiter: `**Refresh 2026-08-04 ...**`.
#: LINE-BOUNDED AND NON-GREEDY ON PURPOSE. The obvious `^\*\*([^*]{0,200})\*\*`
#: is wrong twice: a negated character class MATCHES NEWLINES, so it spans lines
#: and harvests stamps from following ones, and the 200-char bound drops the very
#: node that motivated this (its header is longer). Measured both forms on a
#: two-line fixture — this one is correct. Matched against the RAW line so the
#: run must genuinely start the line.
_APPEND_BOLD_SECTION = re.compile(r"\*\*(.{1,4000}?)\*\*")


def _analyze_node_body(text):
    """Return (line_count, est_tokens, refresh_sections) for a node .md body.

    est_tokens divides by CHARS_PER_TOKEN (see that constant for the measurement
    and why it is not 4). That constant is the SOLE source of the ratio — do not
    add a config key mirroring it, and do not restore chars/4, which under-reports
    every oversized node, always in the flattering direction. refresh_sections
    counts append-grown sweep headings — a markdown heading containing "refresh" /
    "verified values" (case-insensitive), OR a goal-id / ISO-date stamp — the
    structural signature of a recurring-sweep node, which is the shape the rb-2085
    distill procedure targets. The stamp arm matters because THIS tree names
    append-grown sections by goal id (see _APPEND_SECTION_STAMP). Pure (string in,
    tuple out) so crit3 in get_distill_candidates is
    unit-testable without filesystem / path-resolution fixtures. (g-115-1570)
    """
    line_count = 0
    char_count = 0
    refresh_sections = 0
    for line in text.splitlines(keepends=True):
        line_count += 1
        char_count += len(line)
        s = line.lstrip()
        marker = None
        if s.startswith("#"):
            marker = s
        else:
            bold = _APPEND_BOLD_SECTION.match(line)
            if bold:
                marker = bold.group(1)
        if marker is not None:
            low = marker.lower()
            if ("refresh" in low or "verified values" in low
                    or _APPEND_SECTION_STAMP.search(marker)):
                refresh_sections += 1
    return line_count, int(char_count / CHARS_PER_TOKEN), refresh_sections


#: Goal statuses that mean "nobody is on this any more". A terminal owner still
#: answers "has anyone looked at this?", so it is reported — but an OPEN goal
#: outranks it, because the two answer different reader questions.
_OWNER_TERMINAL_STATUSES = frozenset(
    ("completed", "skipped", "expired", "superseded", "decomposed"))


class _OwnerMap(dict):
    """``{stem: goal id | None}`` plus ``rank``: ``{stem: (matched_in_title, owner_is_open)}``.

    A dict subclass rather than a new return shape, so every existing caller,
    and the joins the tests patch in, keeps getting the mapping it always did,
    while the call site can read how STRONG each hit was without a second scan
    of the aspiration store (g-115-10095). ``rank`` holds only the stems that
    resolved and is empty on the fail-open path.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.rank = {}


def _distill_owner_index(stems):
    """Map each node stem -> an owning goal id, or None. ANNOTATION ONLY.

    Answers the one question `--distill-candidates` could never answer: a
    reader of tree-debt output cannot tell "nobody has looked at this" from
    "g-115-8284 owns it, pending". The disposition record already exists — it
    is the per-node goal — and what had never been run is the JOIN. Twice the
    reader re-derived it instead and filed a fresh census: an in-code census of
    ELEVEN on 2026-07-30 and another of ELEVEN on 2026-08-30, 31 days and ~43
    cadence firings apart, same population, two full investigations (sig-229 —
    a contract audit censuses BOTH sides completely and never runs the JOIN).

    Three correctness constraints, each measured rather than assumed:

    * **Read the ARCHIVE too, not just the live store** (guard-1555). A
      completed aspiration is archived and every goal inside it disappears from
      the live store, so a live-only join reports a false ``owned_by: null``.
      Measured 2026-09-07: 3,097 live goals against 2,480 archived — a
      live-only scan is blind to 44% of the corpus.
    * **Match DESCRIPTION as well as TITLE** (guard-2228). An owner names the
      SYMPTOM in its title and the artifact only in its description, so a
      title-only probe is structurally incapable of finding owners that are
      sitting right there, and its empty result reads as "unowned, file it".
    * **Two token sets per stem** — hyphenated and spaced. A stem spelled with
      a space is missed by a hyphenated match and vice versa; that exact miss
      (g-115-4454, whose title spells the stem with a space) is what made a
      3-of-10 "no owner" reading a probe artifact rather than a fact.

    ANNOTATE, NEVER SUPPRESS. The return value is annotation and nothing else:
    no caller may use it to drop or filter a candidate row. ``distill_exempt``
    deliberately does not suppress the read-cap arm (pinned by
    ``test_distill_exemption_does_NOT_suppress_the_readcap_arm``), and an
    ``owned_by`` that filtered would hide genuinely over-cap nodes behind stale
    goals — the opposite of what this exists to do.

    FAIL-OPEN: any read or parse failure yields all-None rather than raising.
    Candidate production must never depend on the aspiration store being
    readable; a missing owner is a weaker annotation, an exception is a broken
    producer.
    """
    owners = _OwnerMap({stem: None for stem in stems})
    if not stems:
        return owners
    try:
        # Late import, deliberately: the daemon imports this module on its load
        # path and only a read-cap candidate needs the aspiration store, so the
        # cost (~0.09s) is paid on the rare branch instead of every import.
        import aspirations as _asp  # noqa: PLC0415

        variants = {}
        for stem in stems:
            low = stem.lower()
            forms = {low, low.replace("-", " "), low.replace("_", " ")}
            # WHOLE TOKEN ONLY (). A form flanked by a letter, digit,
            # underscore or hyphen is part of a longer name: a parent stem must
            # not claim its child's goal, and a short stem must not match inside
            # a word. A space IS a boundary, so a child name written with spaces
            # still matches the parent's spaced form.
            variants[stem] = (forms, re.compile(
                r"(?<![\w-])(?:%s)(?![\w-])"
                % "|".join(re.escape(form) for form in sorted(forms))))

        best = {}
        for path in (_asp.LIVE_PATH, _asp.ARCHIVE_PATH):
            try:
                records = _asp.read_jsonl(path)
            except Exception:
                continue
            for record in records or []:
                for goal in (record.get("goals") or []):
                    gid = goal.get("id")
                    if not gid:
                        continue
                    title = (goal.get("title") or "").lower()
                    body = (goal.get("description") or "").lower()
                    is_open = (goal.get("status") or "") not in _OWNER_TERMINAL_STATUSES
                    for stem, (forms, token) in variants.items():
                        # Substring test first: it is cheap and false for almost
                        # every pair, so the regex runs only where it can matter.
                        in_title = (any(form in title for form in forms)
                                    and token.search(title) is not None)
                        in_body = in_title or (
                            any(form in body for form in forms)
                            and token.search(body) is not None)
                        if not in_body:
                            continue
                        # RANK, do not first-match. Measured 2026-09-07 on this
                        # corpus: description matching is what lifts recall from
                        # 3/6 to 6/6 (guard-2228 — a title-only probe is a null
                        # instrument), but it also lets a CENSUS goal that merely
                        # ENUMERATES node names claim ownership of every node it
                        # counted. 's own addendum lists seven node
                        # stems, so an unranked scan named that goal as the owner
                        # of nodes it only tallied, and picked  over the
                        #  an independent census had identified.
                        # A TITLE hit is a claim ABOUT the node; a description hit
                        # may be a claim about a LIST containing it. So title
                        # outranks description, then open outranks terminal, and
                        # a description-only hit is reported only when nothing
                        # better exists — where the alternative is a false "nobody
                        # has looked at this".
                        rank = (1 if in_title else 0, 1 if is_open else 0)
                        prior = best.get(stem)
                        if prior is None or rank > prior[1]:
                            best[stem] = (gid, rank)
        for stem, hit in best.items():
            owners[stem] = hit[0]
            owners.rank[stem] = hit[1]
    except Exception:
        return {stem: None for stem in stems}
    return owners


def get_distill_candidates(tree, include_skipped=False, *,
                           config_dir=None, resolve_path=None):
    """Return nodes eligible for DISTILL based on utility + structural thresholds.
    Reads thresholds from core/config/tree.yaml pruning section.

    `config_dir` and `resolve_path` are OPTIONAL dependency injections and both
    default to the module-level CLI behavior, so every existing caller is
    unaffected. They exist so the daemon can DELEGATE to this function instead
    of maintaining a second copy: mind_api/src/world/tree_write.py must resolve
    both the config path and each node's .md path through its per-request `ctx`
    (a daemon process may serve a project root that is not this module's), which
    is the only reason its `_get_distill_candidates` was ever a separate
    implementation. That copy then drifted four fixes behind (g-115-4062:
    crit3/read-cap absent, interior nodes skipped by an early `continue`, the
    permissive has_feedback>=1 bar, and distill_exempt unhonoured), producing a
    LIVE read/write disagreement — CLI reported distill debt 558 while the
    daemon reported 807 on the same tree in the same minute, and the daemon's
    number is what lands in post_run_debt and gates backlog-mode escalation
    fleet-wide. Injecting the two path seams is what makes one implementation
    serve both callers; do NOT re-fork this function to add a caller-specific
    path rule (rb-4884: byte-near-identical siblings are a maintenance debt,
    not a design).

    LEAF nodes are evaluated against all three criteria (crit1 low-utility,
    crit2 large-mediocre, crit3 oversized-append-grown). INTERIOR nodes (with
    children) are evaluated against the STRUCTURAL crit3 ONLY (read-cap
    protection, g-115-1570) — the utility triggers crit1/crit2 are leaf-only
    (g-115-2913/rb-4648: an oversized interior hub too big to Read escaped every
    maintenance detector because this loop used to skip interior nodes entirely).

    When include_skipped=True, returns {candidates, skipped} where skipped is a
    list of {node_key, skip_reason}. Skip-reason enum:
      has_children, distill_exempt, insufficient_retrievals, no_feedback,
      insufficient_feedback_votes, stale_retrieval_signal,
      utility_above_threshold.
    (file_not_found / read_error are NOT skip reasons here — a missing file
    just yields line_count=0, which feeds into crit2. distill_exempt is the
    durable coherence judgment g-115-1700/guard-896, suppressing the utility
    triggers crit1/crit2 but NOT the structural crit3. has_children now means
    "interior node, crit3-eligible, crit3 did not trip" — an interior node that
    DOES trip crit3 is returned as a candidate, not skipped.)
    """
    config_path = str((config_dir if config_dir is not None else CONFIG_DIR) / "tree.yaml")
    pruning = {}
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        pruning = cfg.get("pruning", {})
    threshold = pruning.get("distill_utility_threshold", 0.3)
    min_ret = pruning.get("distill_min_retrievals", 5)
    line_threshold = pruning.get("distill_line_threshold", 50)
    line_util_threshold = pruning.get("distill_line_utility_threshold", 0.5)
    # : sparse-feedback + stale-signal filters for the utility
    # triggers. One noise vote made utility_ratio=0 look meaningful (the
    #  has_feedback>=1 gate was too permissive), flagging 525 of 817
    # leaves as a STANDING false-positive pool — and the debt computation
    # below counts the same list, so every debt-keyed gate fired perpetually
    # (post_run_debt 692 vs threshold 40). Utility is evidence only when it
    # rests on enough votes AND recent-enough retrieval.
    min_votes = pruning.get("distill_min_feedback_votes", 3)
    recency_days = pruning.get("distill_recency_days", 45)
    recency_cutoff = date.today() - timedelta(days=recency_days)
    # crit3 (): proactive oversized append-grown sweep node.
    token_cap = pruning.get("distill_token_cap", 25000)            # Read tool ~25k-token cap
    token_ratio = pruning.get("distill_token_ratio", 0.8)          # fire at this fraction of the cap
    token_trigger = token_ratio * token_cap
    refresh_min = pruning.get("distill_refresh_min_sections", 3)   # append-grown = 3+ dated refresh sections

    nodes = tree.get("nodes", {})
    candidates = []
    skipped = []
    for key, node in nodes.items():
        # Interior nodes (with children) are evaluated for the STRUCTURAL
        # read-cap criterion crit3 () ONLY — the utility triggers
        # crit1/crit2 stay leaf-only (an interior hub's low utility is a
        # structural signal owned by decompose/redistribute via child-count,
        # not a distill signal). Before /rb-4648 this loop skipped
        # interior nodes ENTIRELY (an early `continue`), so an oversized
        # interior hub too big to Read (e.g. an ~28.5k-token index node past the
        # ~25k Read cap) escaped ALL THREE distill criteria AND the redistribute
        # body-trigger (retired ) AND decompose (leaf-count) — every
        # maintenance detector was blind to it. crit3 is explicitly structural
        # (fires independent of the utility triggers — see the distill_exempt
        # path below), so an oversized interior node is exactly its target.
        # is_interior suppresses crit1/crit2 symmetrically to is_distill_exempt.
        is_interior = bool(node.get("children"))
        # `.get(k, default)` returns the default only when the key is ABSENT. A
        # key PRESENT with value None returns None, and `None < 0.3` raises
        # TypeError. Measured 2026-07-30: 5 of 1297 nodes carried
        # `utility_ratio: null` (the directive-lane-series-* family) and that was
        # enough to make `tree-read.sh --distill-candidates` exit 1 with "'<' not
        # supported between instances of 'NoneType' and 'float'" — so the DISTILL
        # half of /tree maintain scanned NOTHING, and every debt figure computed
        # from the same list (cmd_stats consumers, backlog-mode escalation) died
        # with it. A whole maintenance operation was inert, and its only symptom
        # was one error line from a scanner nobody reads on the success path.
        # Same class as 2026-07-12_getattr-default-masks-more-framedata (cited in
        # guard-1022): a default that looks defensive and defends nothing.
        rc = node.get("retrieval_count") or 0
        ur_raw = node.get("utility_ratio")
        ur = 0.0 if ur_raw is None else ur_raw
        # None means NEVER MEASURED, which is not the claim "measured, and zero".
        # Coercing it to 0.0 for the comparison ALONE would make these nodes read
        # as low-utility and feed them into exactly the crit1/crit2
        # false-positive pool this function's  /  history
        # exists to drain. Carry the distinction into utility_signal_ok below
        # instead. crit3 is structural and unaffected by design.
        has_utility_value = ur_raw is not None
        th = node.get("times_helpful") or 0
        tn = node.get("times_noise") or 0
        feedback_votes = th + tn
        has_feedback = feedback_votes >= 1
        # : utility is evidence only on >= min_votes feedback events
        # (one noise vote computes ur=0 and mis-fires as "low utility" — the
        #  >=1 gate was necessary but not sufficient) AND a
        # recent-enough last_retrieved (a 2-month-stale signal describes a node
        # nobody consults anymore, not one whose payoff is measured; missing
        # last_retrieved = unverifiable = stale).
        has_min_votes = feedback_votes >= min_votes
        last_ret_raw = str(node.get("last_retrieved") or "")[:10]
        try:
            signal_recent = (date.fromisoformat(last_ret_raw) >= recency_cutoff)
        except ValueError:
            signal_recent = False
        # has_utility_value: an unmeasured utility_ratio is not utility evidence,
        # for the same reason a stale last_retrieved is not (see above).
        utility_signal_ok = has_min_votes and signal_recent and has_utility_value
        # Criterion 1: low utility after sufficient retrievals — but only when
        # we have at least one helpful/noise feedback signal. Before ,
        # crit1 was rc-only; utilization-feedback wasn't firing on tree
        # retrievals (--goal absent), so 108/109 candidates had ur=0.0 and th=tn=0
        # purely from the default. Require real feedback to avoid false positives.
        crit1 = rc >= min_ret and utility_signal_ok and ur < threshold
        # Criterion 2: large node with mediocre payoff
        file_path = node.get("file", "")
        _resolver = resolve_path if resolve_path is not None else resolve_file_path
        abs_path = str(_resolver(file_path)) if file_path else ""
        line_count = 0
        est_tokens = 0
        refresh_sections = 0
        if abs_path and os.path.exists(abs_path):
            with open(abs_path, "r", encoding="utf-8") as f:
                line_count, est_tokens, refresh_sections = _analyze_node_body(
                    f.read())
        # crit2 requires feedback too — same root cause as crit1 (zero-feedback
        # nodes have ur=0.0 by default and mis-fire as "mediocre"). .
        # : same min-votes + recency bar as crit1 (utility_signal_ok).
        crit2 = line_count > line_threshold and ur < line_util_threshold and rc >= min_ret and utility_signal_ok
        # Criterion 3 (): proactive oversized append-grown sweep node.
        # Fires BEFORE the node trips the Read ~25k-token cap that forces
        # read-before-edit to re-read it on every recurring sweep (rb-2085's
        # reactive-distill trigger). STRUCTURAL — independent of
        # utility_ratio/feedback (crit1/crit2): the problem is the node is too
        # large to Read at all, not that its payoff is low (these sweep nodes
        # are typically HIGH-utility, so crit2's ur<0.5 gate never catches them).
        # SPLIT INTO TWO ARMS (, filed by echo). crit3 conflated two
        # questions, and ANDing them made the read-cap question unanswerable for a
        # node that is oversized WITHOUT being append-grown:
        #   (1) READ-CAP PROTECTION — a body past the cap cannot be Read at all.
        #       Wholly independent of HOW the node grew.
        #   (2) DISTILL-ACTION SUITABILITY — the rb-2085 procedure (archive
        #       verbatim + keep newest-N + dated rollup) only makes sense when
        #       there ARE dated sections to roll up.
        # The append-grown requirement is correct for (2) and wrong for (1). Do
        # NOT instead loosen refresh_min: that would recommend `distill` for nodes
        # where distill is the wrong action, which is the false-positive class the
        # distill_refresh_min_sections comment deliberately guards.
        #
        # Resolution follows this framework's OWN precedent rather than inventing
        # one:  hit the same shape on the interior-node axis and fixed it
        # by SEPARATING trigger from action. Same split here on the size axis —
        # the size test fires on its own, and recommended_action branches on
        # append-grown-ness into the EXISTING emitted vocabulary (`distill` /
        # `regroup`; get_redistribute_candidates emits `regroup`, so no new action
        # string is invented).
        oversized = est_tokens >= token_trigger
        append_grown = refresh_sections >= refresh_min
        crit3 = oversized and append_grown            # read-cap + distill is right
        crit3_readcap = oversized and not append_grown  # read-cap only; distill is WRONG
        # A `redistribute` exemption DOES suppress the read-cap-only arm, because
        # `regroup` is the redistribute family and an intentionally-wide
        # chronological hub has already opted out of exactly that action. A
        # `distill` exemption does NOT suppress it — that flag speaks to the wrong
        # action. (The distill arm's own exemption semantics are unchanged below.)
        if crit3_readcap and "redistribute" in _node_maintain_exempt(node):
            crit3_readcap = False
        #  / guard-896: a node durably marked distill-exempt via the
        # coherence gate (rb-94 body-read judgment) is suppressed from the UTILITY
        # triggers — low retrieval signals niche value, not bloat, so distilling it
        # would DESTROY load-bearing context. This mirrors how "decompose"/
        # "redistribute" exempt their detectors, EXCEPT it is inline (not a
        # top-of-loop continue) because crit3 (oversized append-grown, )
        # is STRUCTURAL + non-destructive (archive+keep-newest): an exempt node too
        # big to Read must STILL get the rollup, so the exemption clears crit1/crit2
        # only and leaves crit3 to fire.
        is_distill_exempt = "distill" in _node_maintain_exempt(node)
        if is_distill_exempt or is_interior:
            # is_interior (): crit1/crit2 are leaf-utility criteria;
            # an interior hub gets crit3 (structural read-cap) ONLY. Same
            # suppression shape as distill_exempt.
            crit1 = crit2 = False
        if crit1 or crit2 or crit3 or crit3_readcap:
            # crit3 before crit3_readcap: they are mutually exclusive by
            # construction (append_grown vs not), so order only documents intent.
            trigger = ("oversized_append_grown" if crit3
                       else "oversized_not_append_grown" if crit3_readcap
                       else "low_utility" if crit1 else "large_mediocre")
            # recommended_action is what makes the split useful to a caller: the
            # read-cap-only arm must NOT be handed the rb-2085 distill procedure,
            # because there are no dated sections to roll up. `regroup` is the
            # action get_redistribute_candidates already emits ().
            #
            # SCOPE OF THE CLAIM (see the READ-SITE CAVEAT at CHARS_PER_TOKEN,
            #  / guard-2006): both oversized_* triggers fire at
            # token_ratio (0.8) of the cap, so they are PROACTIVE FLAGS and are
            # NOT assertions that a node exceeds the Read cap. Do not read them
            # as one. A consumer that needs a genuine over-cap claim — anything
            # that turns this into structural surgery — must apply that caveat's
            # bias-independent floor (chars >= 25000*2.61 = 65_250) or re-measure
            # with a real tokenizer; between 57_500 and 65_250 chars the verdict
            # is UNKNOWN, not over. `regroup` is deliberately safe under that
            # uncertainty (it moves children, it does not destroy content), which
            # is why the early trigger is the right default here.
            recommended_action = "regroup" if crit3_readcap else "distill"
            # : why the debt FLOOR does not count this row (None = it
            # counts). crit3/crit3_readcap fire at token_ratio of the cap, so a
            # row still BELOW the cap itself is an early flag, not an unreadable
            # node: a recorded distill exemption is the coherence judgment that a
            # rollup would destroy it, an unexempt row is a pre-emptive flag. At
            # or above the cap it counts, exempt or not (the exemption speaks to
            # the wrong action, see crit3_readcap above). `<` not `<=`: est runs
            # high by up to ~13.5% (READ-SITE CAVEAT), so the cap itself and the
            # UNKNOWN band above it stay counted. KNOWN LIMIT: est runs LOW on
            # dense nodes, so an under-cap row can be over the real cap; see
            # core/config/rationale/tree-debt-floor-unowned.md.
            floor_excluded = None
            if (crit3 or crit3_readcap) and est_tokens < token_cap:
                floor_excluded = ("exempt_under_cap" if is_distill_exempt
                                  else "proactive_under_cap")
            candidates.append({
                "key": key,
                "utility_ratio": ur,
                "retrieval_count": rc,
                "times_helpful": th,
                "times_noise": tn,
                "line_count": line_count,
                "est_tokens": est_tokens,
                "refresh_sections": refresh_sections,
                "file": file_path,
                "trigger": trigger,
                "recommended_action": recommended_action,
                #  (the label above): None, "exempt_under_cap" or
                # "proactive_under_cap". Emitted on every row, like `trigger`.
                "floor_excluded": floor_excluded,
                # Filled in AFTER the loop for read-cap rows only (see the
                # annotation block below). Present on every row so the emitted
                # schema is stable for consumers — `trigger` and
                # `recommended_action` are emitted unconditionally and this is
                # the same shape.
                "owned_by": None,
                # Strength of the `owned_by` hit, filled beside it ():
                # where the owner matched ("title" | "description") and whether
                # that goal is still open. A skip-as-owned is licensed only by
                # owner_match == "title" AND owner_open == True; see the
                # OWNERSHIP paragraph in core/config/tree-modes/maintain.md.
                "owner_match": None,
                "owner_open": None,
            })
        elif include_skipped:
            # Attribute the skip to the most specific gate that failed.
            # Interior nodes first (): they are crit3-eligible ONLY,
            # so the leaf-utility skip reasons below (insufficient_retrievals,
            # no_feedback, ...) do not describe why they were skipped — crit3
            # simply did not trip. Preserve the "has_children" skip_reason so
            # telemetry that counts it stays valid (its meaning refines from
            # "not evaluated at all" to "interior, crit3-eligible, crit3 not
            # tripped").
            # distill_exempt next (the durable coherence judgment, ) —
            # mirrors get_decompose_candidates' decompose_exempt skip_reason.
            if is_interior:
                skipped.append({"node_key": key, "skip_reason": "has_children"})
            elif is_distill_exempt:
                skipped.append({"node_key": key, "skip_reason": "distill_exempt"})
            elif rc < min_ret:
                skipped.append({"node_key": key, "skip_reason": "insufficient_retrievals"})
            elif not has_feedback:
                skipped.append({"node_key": key, "skip_reason": "no_feedback"})
            elif not has_min_votes:
                # : 1..min_votes-1 feedback events — utility_ratio
                # exists but rests on too few votes to act on.
                skipped.append({"node_key": key,
                                "skip_reason": "insufficient_feedback_votes"})
            elif not signal_recent:
                # : enough votes, but last_retrieved is older than
                # distill_recency_days (or missing) — signal too stale to act on.
                skipped.append({"node_key": key,
                                "skip_reason": "stale_retrieval_signal"})
            else:
                skipped.append({"node_key": key, "skip_reason": "utility_above_threshold"})
    # Surface proactive oversized-append-grown candidates FIRST: they block Read
    # entirely (rb-2085), so they must win the max_distill_per_invocation budget
    # over low-utility / large-mediocre leaves. Within each tier, lowest utility
    # first (preserves the prior ordering for crit1/crit2 candidates). ()
    # BOTH read-cap triggers share tier 0 (): an over-cap node is
    # unreadable regardless of how it grew, so ranking it behind a low-utility
    # leaf would re-create the invisibility the arm-split just fixed — the arm
    # would fire and then never surface within a per-invocation cap.
    _READ_CAP_TRIGGERS = ("oversized_append_grown", "oversized_not_append_grown")
    # OWNERSHIP ANNOTATION ( scope addendum). Read-cap rows only: they
    # are the ones a reader triages against the goal queue, and scoping the join
    # to them keeps it off the common path (the store scan is skipped entirely
    # when no read-cap candidate fired). ANNOTATE, NEVER SUPPRESS — this adds a
    # field and removes no row; `distill_exempt` already declines to suppress
    # this arm, and an owner-based filter would hide genuinely over-cap nodes
    # behind stale goals.
    _readcap_rows = [c for c in candidates if c["trigger"] in _READ_CAP_TRIGGERS]
    if _readcap_rows:
        # FAIL-OPEN AT THE CALL SITE, not only inside the helper. The helper
        # already swallows store errors, but "candidate production must never
        # depend on the aspiration store" is a property of THIS function, and a
        # guarantee that lives only in the callee is one refactor away from
        # being gone. Pinned by
        # test_a_raising_join_does_not_break_candidate_production, which caught
        # exactly this: the first cut annotated outside a try and a raising join
        # took the whole producer down with it.
        try:
            _owners = _distill_owner_index(
                sorted({str(c["key"]).rsplit("/", 1)[-1] for c in _readcap_rows}))
            _rank = getattr(_owners, "rank", {})
            for _c in _readcap_rows:
                _stem = str(_c["key"]).rsplit("/", 1)[-1]
                _c["owned_by"] = _owners.get(_stem)
                if _stem in _rank:
                    _c["owner_match"] = "title" if _rank[_stem][0] else "description"
                    _c["owner_open"] = bool(_rank[_stem][1])
        except Exception:
            # Rows keep the `owned_by: None` they were emitted with. A weaker
            # annotation is the correct degradation; a broken producer is not.
            pass
    candidates.sort(key=lambda x: (0 if x["trigger"] in _READ_CAP_TRIGGERS else 1, x["utility_ratio"]))
    if include_skipped:
        return {"candidates": candidates, "skipped": skipped}
    return candidates


# The /tree maintain shrink operations (MERGE, PRUNE, RETIRE, interior REVIEW)
# had no scanner: the model hand-found candidates and, for every PRUNE/RETIRE
# hit, Read the .md to count body lines (LLM-reduction item 314). The rules
# below are maintain.md's, moved into code. A skipped Read was how the
#  sweep nearly pruned 25 content-bearing nodes ().
SHRINK_OPS = ("merge", "prune", "retire", "review")
#: maintain.md "Interior node review": every child below this utility_ratio.
_INTERIOR_REVIEW_UTILITY = 0.3


class ShrinkConfigError(Exception):
    """core/config/tree.yaml could not supply a shrink threshold."""


def _shrink_node_body(text):
    """Return (front_matter_text, non_blank_body_lines) for a node .md.

    Front matter is the block between a FIRST-line `---` and the next `---`
    line; a later `---` is a body horizontal rule. Blank and whitespace-only
    lines are not counted (maintain.md's body-read gate).
    """
    lines = text.splitlines()
    fm_lines = []
    body = lines
    if lines and lines[0].rstrip() == "---":
        for i in range(1, len(lines)):
            if lines[i].rstrip() == "---":
                fm_lines, body = lines[1:i], lines[i + 1:]
                break
    return "\n".join(fm_lines), sum(1 for ln in body if ln.strip())


def _shrink_fm_session(fm_text):
    """`last_update_trigger.session` as an int, or None when absent/unparseable."""
    try:
        fm = yaml.safe_load(fm_text) if fm_text else None
    except yaml.YAMLError:
        return None
    trig = fm.get("last_update_trigger") if isinstance(fm, dict) else None
    session = trig.get("session") if isinstance(trig, dict) else None
    if isinstance(session, bool) or not isinstance(session, int):
        return None
    return session


def get_shrink_candidates(tree, op=None, include_skipped=False, *,
                          config_dir=None, resolve_path=None,
                          current_session=None):
    """Return MERGE / PRUNE / RETIRE / interior-REVIEW candidates for /tree maintain.

    Same `config_dir` / `resolve_path` seams as get_distill_candidates, so a
    daemon caller delegates here instead of forking a copy (g-115-4062).
    `current_session` is the aspirations-meta session_count; None means every
    RETIRE age is unknown, and an unknown age is never eligible.

    Raises ShrinkConfigError when tree.yaml or a threshold is unreadable: a
    read failure must never come back as an empty candidate list.

    Returns {thresholds, current_session, <op>: [rows]...} for `op` (or all
    four). Each row carries `verdict`; a RETIRE row whose body is
    content-bearing has verdict "review" (retrieval_indexing_gap) and is never
    retired. With include_skipped, `skipped` maps op -> [{node_key,
    skip_reason, ...}]. Skip reasons: growing, has_children, l1_domain,
    articles_present, above_merge_threshold, retrieved, body_unreadable,
    content_bearing, age_unknown, too_young.
    """
    config_path = (config_dir if config_dir is not None else CONFIG_DIR) / "tree.yaml"
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        merge_threshold = cfg["config"]["merge_threshold"]
        pruning = cfg["pruning"]
        stub_threshold = pruning["prune_stub_line_threshold"]
        retire_sessions = pruning["retire_sessions_unused"]
    except (OSError, yaml.YAMLError, KeyError, TypeError) as e:
        raise ShrinkConfigError("%s: %s: %s" % (config_path, type(e).__name__, e))

    if op is not None and op not in SHRINK_OPS:
        raise ValueError("op must be one of %s, got %r" % (", ".join(SHRINK_OPS), op))
    ops = (op,) if op else SHRINK_OPS
    nodes = tree.get("nodes", {})
    _resolver = resolve_path if resolve_path is not None else resolve_file_path
    bodies = {}

    def body(key, node):
        # (body_lines, fm_session); body_lines None = unreadable, never "empty".
        if key not in bodies:
            file_path = node.get("file", "")
            if not file_path:
                bodies[key] = (None, None)
                return bodies[key]
            try:
                with open(str(_resolver(file_path)), "r", encoding="utf-8") as f:
                    fm_text, lines = _shrink_node_body(f.read())
                bodies[key] = (lines, _shrink_fm_session(fm_text))
            except (OSError, UnicodeDecodeError, ValueError, TypeError):
                bodies[key] = (None, None)
        return bodies[key]

    def row(key, node, verdict, **extra):
        out = {"key": key, "parent": node.get("parent"),
               "depth": node.get("depth", 0),
               "article_count": node.get("article_count") or 0,
               "retrieval_count": node.get("retrieval_count") or 0,
               "growth_state": node.get("growth_state", "stable"),
               "file": node.get("file", ""), "verdict": verdict}
        out.update(extra)
        return out

    result = {"thresholds": {"merge_threshold": merge_threshold,
                             "prune_stub_line_threshold": stub_threshold,
                             "retire_sessions_unused": retire_sessions,
                             "interior_review_utility": _INTERIOR_REVIEW_UTILITY},
              "current_session": current_session}
    skipped = {}
    for name in ops:
        rows, skips = [], []

        def skip(key, reason, **extra):
            skips.append(dict({"node_key": key, "skip_reason": reason}, **extra))

        for key, node in nodes.items():
            depth = node.get("depth", 0)
            children = node.get("children") or []
            growing = node.get("growth_state") == "growing"
            if name == "review":
                if not children:
                    continue
                kids = [nodes[c] for c in children if c in nodes]
                # None = never measured, not "measured low" (as in distill).
                if kids and all(k.get("utility_ratio") is not None
                                and k["utility_ratio"] < _INTERIOR_REVIEW_UTILITY
                                for k in kids):
                    rows.append(row(key, node, "review",
                                    reason="all_children_low_utility",
                                    child_count=len(kids)))
                continue
            if children:
                skip(key, "has_children")
                continue
            if growing:
                skip(key, "growing")
                continue
            articles = node.get("article_count") or 0
            if name == "merge":
                if articles <= merge_threshold:
                    rows.append(row(key, node, "merge"))
                else:
                    skip(key, "above_merge_threshold")
                continue
            if depth <= 1:
                skip(key, "l1_domain")
                continue
            if name == "prune":
                if articles != 0:
                    skip(key, "articles_present")
                    continue
                lines, _ = body(key, node)
                if lines is None:
                    skip(key, "body_unreadable")
                elif lines >= stub_threshold:
                    skip(key, "content_bearing", body_lines=lines)
                else:
                    rows.append(row(key, node, "prune", body_lines=lines))
                continue
            # retire
            if (node.get("retrieval_count") or 0) != 0:
                skip(key, "retrieved")
                continue
            lines, fm_session = body(key, node)
            age = None
            if fm_session is not None and current_session is not None:
                age = current_session - fm_session
            age_source = "front_matter" if age is not None else "unknown"
            if age is None:
                skip(key, "age_unknown", age_source=age_source)
            elif age < retire_sessions:
                skip(key, "too_young", age_sessions=age)
            elif lines is None:
                skip(key, "body_unreadable")
            elif lines >= stub_threshold:
                rows.append(row(key, node, "review", body_lines=lines,
                                age_sessions=age, age_source=age_source,
                                reason="retrieval_indexing_gap"))
            else:
                rows.append(row(key, node, "retire", body_lines=lines,
                                age_sessions=age, age_source=age_source))
        result[name] = rows
        if name != "review":
            skipped[name] = skips
    if include_skipped:
        result["skipped"] = skipped
    return result


# : the DEBT AGGREGATE is actionable debt, not the raw candidate
# count. 95.8% of distill candidates are bare `low_utility` -- a trigger the
# framework's OWN distill gate documents as over-flagging (rb-94 / guard-896 /
# : low retrieval signals under-instrumentation / niche value, NOT
# bloat; the prescribed per-node outcome is maintain_exempt, not distill).
# Counting them as debt keeps the auto-backlog predicate (debt > threshold*3
# = 120) armed PERMANENTLY even though the actionable population is ~32.
#
# This helper narrows the DEBT AGGREGATE ONLY. It excludes bare `low_utility`
# and nothing else: the read-cap arms (oversized_append_grown /
# oversized_not_append_grown) and large_mediocre are all genuinely actionable
# (a body past the Read cap is unreadable regardless of how it grew;
# large_mediocre carries a min-votes + recency bar). It never filters or
# mutates the candidate list itself, so --distill-candidates callers keep
# seeing the full population. Do NOT widen the exclusion set to make the
# number go down -- that is the per-node coherence judgment the gate
# explicitly requires by body-reading (goal option (c), rejected);
# automating it converts a safety gate into a rubber stamp.
_ACTIONABLE_DISTILL_EXCLUDE = frozenset({"low_utility"})


def actionable_distill_count(candidates):
    """Count the distill CANDIDATES that are actually debt ().

    `candidates` is the return of get_distill_candidates -- a plain list of
    candidate dicts (each with a `trigger` field), or the `candidates` value
    of its include_skipped `{candidates, skipped}` shape. Bare `low_utility`
    rows are the over-flag class this function excludes; every other trigger
    counts. The input is not mutated and the full list is never filtered here.
    """
    if isinstance(candidates, dict):
        candidates = candidates.get("candidates", [])
    return sum(
        1 for c in candidates
        if c.get("trigger") not in _ACTIONABLE_DISTILL_EXCLUDE
    )


def owned_open_distill_count(candidates):
    """Count the ACTIONABLE distill rows a standard /tree maintain pass is
    licensed to CITE rather than act on (g-115-12249).

    A row is citable only in the strongest form OWNERSHIP accepts for a cite
    (tree-modes/maintain.md DISTILL step 1, g-115-10095 / guard-6849): owner_match == "title"
    AND owner_open is True. A description-match open owner may be a census
    goal that merely enumerates the node — a pass would ACT on such a row, so
    it is not counted here (excluding it would undercount the debt a pass can
    reach and let real debt go unmaintained). Rows with no annotation count
    as UNOWNED in every case the annotation is absent for: the owner join is
    fail-open (an unreadable store leaves owner_match/owner_open all-None),
    and the floor's fail direction must be toward FIRING, not toward a
    silent exemption (the over-flag class hid exactly that way, g-115-5421).

    `candidates` accepts the same shapes as actionable_distill_count; the
    input is not mutated. Only read-cap rows ever carry the annotation (the
    join is scoped to them), so large_mediocre / low_utility rows count as
    unowned by construction.
    """
    if isinstance(candidates, dict):
        candidates = candidates.get("candidates", [])
    return sum(
        1 for c in candidates
        if c.get("trigger") not in _ACTIONABLE_DISTILL_EXCLUDE
        and c.get("owner_match") == "title"
        and c.get("owner_open") is True
    )


def floor_excluded_distill_counts(candidates):
    """Count the actionable distill rows the debt FLOOR does not count
    (g-115-13422), per group.

    get_distill_candidates stamps each row's `floor_excluded` label
    ("exempt_under_cap" | "proactive_under_cap" | None) beside the facts it is
    decided from; this counts the labelled rows. A row that
    owned_open_distill_count already reports is skipped here, so owned_by_open
    and the two groups PARTITION the rows (each reported once) and
    total = owned_by_open + the two groups + unowned_actionable. A row with no
    label (an older producer, a hand-built row) is not excluded: the floor's
    fail direction is toward firing.

    Returns {"exempt_under_cap", "proactive_under_cap", "max_est_tokens"};
    max_est_tokens is the largest est_tokens among the excluded rows (None when
    there are none), the leading indicator the exclusion would otherwise hide.
    `candidates` accepts the same shapes as actionable_distill_count; the input
    is not mutated.
    """
    if isinstance(candidates, dict):
        candidates = candidates.get("candidates", [])
    out = {"exempt_under_cap": 0, "proactive_under_cap": 0,
           "max_est_tokens": None}
    for c in candidates:
        group = c.get("floor_excluded")
        if group not in ("exempt_under_cap", "proactive_under_cap"):
            continue
        if owned_open_distill_count([c]):
            continue  # citable already: reported once, under owned_by_open
        out[group] += 1
        est = c.get("est_tokens") or 0
        if out["max_est_tokens"] is None or est > out["max_est_tokens"]:
            out["max_est_tokens"] = est
    return out


def get_children(tree, key):
    """Return immediate children of a node as JSON array with defaults."""
    nodes = tree.get("nodes", {})
    if key not in nodes:
        print("Node not found: " + key, file=sys.stderr)
        sys.exit(1)

    node = nodes[key]
    children_keys = node.get("children", [])
    result = []
    for ck in children_keys:
        if ck in nodes:
            child = apply_defaults(nodes[ck])
            child["key"] = ck
            result.append(child)
    return result


def compute_stats(tree, by_l1=False):
    """Compute tree statistics.

    by_l1 (S1): when True, includes a `by_l1` field with per-L1 structural
    mass, retrieval volume, utility aggregates, mean confidence, and
    capability-level distribution. Off by default to keep the existing
    stats payload stable for legacy callers.
    """
    nodes = tree.get("nodes", {})
    by_depth = {}
    interior_count = 0
    leaf_count = 0

    for key, node in nodes.items():
        depth = node.get("depth", 0)
        depth_str = str(depth)
        by_depth[depth_str] = by_depth.get(depth_str, 0) + 1

        children = node.get("children", [])
        if children:
            interior_count += 1
        else:
            leaf_count += 1

    result = {
        "total_nodes": len(nodes),
        "by_depth": by_depth,
        "interior_count": interior_count,
        "leaf_count": leaf_count,
    }
    if by_l1:
        result["by_l1"] = _compute_by_l1_stats(nodes)
    return result


_CANONICAL_END_SECTIONS = {"verified values", "decision rules"}


def _qualifies_for_decomposition(abs_path):
    """Semantic-structure gate: is this file actually decompose-shaped?

    Tightened heuristic (g-240-35): 75% of line-count-only candidates were
    false positives (flat prose with 0 sections, priority-bucket roadmaps,
    nodes where half the sections are canonical end-sections). A decomposable
    node is one with multiple substantive sub-concepts, each weighty enough
    to become its own child node.

    Requires ALL of:
      1. >=4 non-end ## sections (not ### or #)
      2. Average non-end-section length > 10 lines

    Returns (qualifies, skip_reason | None).
    Skip reasons: insufficient_sections, short_sections_avg.
    """
    try:
        with open(abs_path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        # Caller already handled read errors above; if we reach here with
        # one, fail-open (qualifies) so the candidate is still surfaced.
        return True, None
    # Strip YAML front matter (---\n...\n---)
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            body = text[end + 4:]
    lines = body.splitlines()
    # Collect ## sections with their line offsets (not ### — level 2 only).
    section_starts = [
        (i, ln.lstrip("# ").strip())
        for i, ln in enumerate(lines)
        if ln.startswith("## ") and not ln.startswith("### ")
    ]
    # Filter canonical end-sections (Verified Values / Decision Rules) — these
    # are reference appendices, not decomposable concepts.
    non_end_sections = [
        (i, title) for (i, title) in section_starts
        if title.lower() not in _CANONICAL_END_SECTIONS
    ]
    if len(non_end_sections) < 4:
        return False, "insufficient_sections"
    # Compute average non-end-section length (line span from start to next ##).
    non_end_indices = {i for (i, _) in non_end_sections}
    all_starts = [i for (i, _) in section_starts]
    spans = []
    for i, _ in non_end_sections:
        next_starts = [s for s in all_starts if s > i]
        end_idx = next_starts[0] if next_starts else len(lines)
        spans.append(end_idx - i)
    avg_span = sum(spans) / len(spans) if spans else 0
    if avg_span <= 10:
        return False, "short_sections_avg"
    return True, None


def _subtree_leaf_counts(nodes):
    """Map every node key -> number of leaf descendants in its subtree.

    A leaf (no children) counts as 1 (itself); an interior node's count is the
    sum of its children's counts. Memoized post-order over the node dict.
    Cycle- and dangling-child-safe: a child key absent from `nodes` contributes
    0, and a back-edge in a malformed cycle resolves to 0 without crashing
    (validate_tree owns flagging structural corruption — this helper must never
    raise on a bad tree). Used by the K=D=4 retrieval-locality checks
    (g-306-13): a node whose subtree leaf count exceeds the leaf cap is a
    retrieval entry point that violates the Zhong <=64-leaves locality bound.
    """
    counts = {}
    visiting = set()

    def _count(key):
        if key in counts:
            return counts[key]
        node = nodes.get(key)
        if node is None:
            return 0
        children = node.get("children", [])
        if not children:
            counts[key] = 1
            return 1
        if key in visiting:
            return 0  # cycle back-edge — contribute 0, let the outer frame finish
        visiting.add(key)
        total = 0
        for child in children:
            total += _count(child)
        visiting.discard(key)
        counts[key] = total
        return total

    for k in nodes:
        _count(k)
    return counts


# Maintenance actions a node may be durably exempted from via its optional
# per-node `maintain_exempt` field (). A one-time semantic judgment
# (set through /tree maintain's coherence gate) records that a node is
# intentionally wide — a coherent interior hub (overview, chronological
# build/research log) or a grandfathered top-level taxonomy cut — so the
# candidate detectors below skip it instead of re-surfacing it every sweep.
# Symmetric across the candidate detectors: "decompose" exempts from
# get_decompose_candidates, "redistribute" from get_redistribute_candidates,
# and "distill" from get_distill_candidates' UTILITY triggers (crit1/crit2) — a
# coherence judgment (guard-896 / ) that a low-RETRIEVAL node is
# niche-but-valuable, not bloated (the util_ratio over-flag class, sibling of
# the  article_count=0 over-flag). NOTE distill-exempt does NOT suppress
# the STRUCTURAL oversized-append-grown trigger (crit3, ): a coherent
# node too big to Read still gets the non-destructive rollup (archive+keep-newest).
MAINTAIN_EXEMPT_ACTIONS = {"decompose", "redistribute", "distill"}


def _node_maintain_exempt(node):
    """Return the set of maintenance actions a node is durably exempted from.

    Reads the optional per-node `maintain_exempt` field (g-115-1648). Accepts a
    list/tuple/set (canonical), a bare string (single action), or absent/None
    (no exemption). Permissive by design — an unknown or malformed value yields
    no exemption (the detector simply never matches), so a typo is a silent
    no-op that validate_tree surfaces as a warning rather than a hard error.
    """
    raw = node.get("maintain_exempt")
    if not raw:
        return set()
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, (list, tuple, set)):
        return set(raw)
    return set()


def get_decompose_candidates(tree, include_skipped=False):
    """Return non-root nodes whose retrieval subtree exceeds the leaf cap.

    STRUCTURAL trigger (g-306-13): a node is a decompose candidate when the
    number of leaves under it exceeds K_max^(D_retrieval-1) (the Zhong <=64
    retrieval-locality bound) — NOT when its .md file exceeds a line count. The
    line-count trigger (decompose_threshold) is retired here per g-306-13
    outcome 3: existing tree depth is line-count-decompose residue (board
    decision msg-20260619-075228-bravo-086). Root (depth 0) is excluded — it
    holds every leaf and is the routing index, not a retrieval entry point.

    Recommended action: decompose — add intermediate grouping so any retrieval
    entry point sees <=leaf_cap leaves. Existing depth-5..8 nodes are
    GRANDFATHERED; the maintain path regroups opportunistically, never
    force-migrates (see core/config/tree-modes/maintain.md).

    A node carrying "decompose" in its `maintain_exempt` field (g-115-1648) is
    skipped regardless of subtree size — a durable coherence judgment that the
    node is intentionally broad.

    When include_skipped=True, returns {candidates, skipped} where skipped is a
    list of {node_key, skip_reason}. Skip-reason enum: is_root,
    decompose_exempt, within_leaf_cap.
    """
    leaf_cap = _config_leaf_cap()
    nodes = tree.get("nodes", {})
    leaf_counts = _subtree_leaf_counts(nodes)
    candidates = []
    skipped = []
    for key, node in nodes.items():
        depth = node.get("depth", 0)
        if depth < 1:
            if include_skipped:
                skipped.append({"node_key": key, "skip_reason": "is_root"})
            continue
        if "decompose" in _node_maintain_exempt(node):
            if include_skipped:
                skipped.append({"node_key": key, "skip_reason": "decompose_exempt"})
            continue
        subtree_leaves = leaf_counts.get(key, 0)
        if subtree_leaves > leaf_cap:
            candidates.append({
                "key": key,
                "file": node.get("file", ""),
                "depth": depth,
                "child_count": len(node.get("children", [])),
                "subtree_leaves": subtree_leaves,
                "leaf_cap": leaf_cap,
                "reason": "leaf_overflow",
                "recommended_action": "decompose",
                "growth_state": node.get("growth_state", "stable"),
            })
        elif include_skipped:
            skipped.append({"node_key": key, "skip_reason": "within_leaf_cap"})
    candidates.sort(key=lambda c: c["subtree_leaves"], reverse=True)
    if include_skipped:
        return {"candidates": candidates, "skipped": skipped}
    return candidates


def get_redistribute_candidates(tree, include_skipped=False):
    """Return interior nodes with more than K_max children (regroup candidates).

    STRUCTURAL trigger (g-306-13): a node is a regroup candidate when it has
    more than K_max children (the Zhong K=4 fan-out cap) — NOT when its .md
    body exceeds a line count. The line-count body trigger is retired here per
    g-306-13 outcome 3.

    Recommended action: regroup — group the >K_max children under <=K_max
    intermediate category nodes (balanced regrouping on overflow). Existing
    depth-5..8 nodes are GRANDFATHERED; the maintain path regroups
    opportunistically (see core/config/tree-modes/maintain.md).

    A node carrying "redistribute" in its `maintain_exempt` field (g-115-1648)
    is skipped regardless of child count — symmetric to the decompose path, for
    coherent interior hubs (overviews, chronological build/research logs) that
    are intentionally wide and would be fragmented by a regroup.

    When include_skipped=True, returns {candidates, skipped} where skipped is a
    list of {node_key, skip_reason}. Skip-reason enum: no_children,
    redistribute_exempt, within_k_max.
    """
    k_max = _config_k_max()
    nodes = tree.get("nodes", {})
    candidates = []
    skipped = []
    for key, node in nodes.items():
        children = node.get("children", [])
        if not children:
            if include_skipped:
                skipped.append({"node_key": key, "skip_reason": "no_children"})
            continue  # leaves handled by get_decompose_candidates
        if "redistribute" in _node_maintain_exempt(node):
            if include_skipped:
                skipped.append({"node_key": key, "skip_reason": "redistribute_exempt"})
            continue
        if len(children) > k_max:
            candidates.append({
                "key": key,
                "file": node.get("file", ""),
                "depth": node.get("depth", 0),
                "child_count": len(children),
                "children": children,
                "k_max": k_max,
                "reason": "k_overflow",
                "recommended_action": "regroup",
                "growth_state": node.get("growth_state", "stable"),
            })
        elif include_skipped:
            skipped.append({"node_key": key, "skip_reason": "within_k_max"})
    candidates.sort(key=lambda c: c["child_count"], reverse=True)
    if include_skipped:
        return {"candidates": candidates, "skipped": skipped}
    return candidates


def _path_exists_longsafe(abs_path):
    """os.path.exists that survives Windows MAX_PATH (260-char limit).

    On Windows, paths >= 260 chars return False from os.path.exists even when
    the file exists. The \\\\?\\ prefix bypasses the legacy limit. We try the
    plain path first (fast path), then the long-path form on Windows.
    """
    if os.path.exists(abs_path):
        return True
    if os.name == "nt" and not abs_path.startswith("\\\\?\\"):
        return os.path.exists("\\\\?\\" + abs_path)
    return False


def _canonical_path_key(p):
    """Return a canonical comparison key for a filesystem path.

    Strips the Windows `\\\\?\\` extended-length prefix and lowercases on
    Windows (where NTFS is case-insensitive by default). Used to compare paths
    from different sources — e.g. `_tree.yaml` node files (which may be
    `_longpath_safe`-wrapped above 260 chars) vs `os.walk` output (which is
    not). Without this, comparison fails at exactly MAX_PATH even though both
    sides reference the same file. See validate_tree orphan-check.

    NOTE: the lowercase assumes NTFS default (case-insensitive). If the tree
    ever lands on a case-sensitive Windows directory (per-dir flag enabled) or
    a case-sensitive bind mount, remove the lowercase branch — otherwise
    Foo.md and foo.md will incorrectly compare equal and mask real orphans.
    """
    s = os.path.normpath(str(p))
    if os.name == "nt" and s.startswith("\\\\?\\"):
        s = s[4:]
    if os.name == "nt":
        s = s.lower()
    return s


def _iter_body_md_refs(nodes):
    """Yield (referencing_key, raw_ref, rel, body_abs) for every unique
    backtick-quoted .md tree-node reference in every node body.

    rel = the reference path relative to the tree root (`world/knowledge/tree/`
    stripped, or an L1-first path left as-is). body_abs = the on-disk path the
    body was read from. Shared by validate_tree (dangling-ref detection,
    g-115-1419) and tree-inbound-ref-fix.py (post-reparent inbound-ref repair,
    g-115-1830). Fail-open: unreadable bodies are skipped. Ellipsis placeholders
    and non-tree refs (core/, .claude/, world/conventions/, ...) are out of
    scope to keep false positives low. rb-8: treat every cross-reference as a
    positive-state assertion.
    """
    import re  # local: keeps the whole  feature one contiguous block
    # Derive the live set of L1 tree directories from node files (domain-agnostic
    # — never hardcode category names; the tree owns its own taxonomy).
    known_l1 = set()
    for _n in nodes.values():
        _fp = _n.get("file")
        if not _fp:
            continue
        _rel = _fp
        if _rel.startswith("world/knowledge/tree/"):
            _rel = _rel[len("world/knowledge/tree/"):]
        elif _rel.startswith(("world/", "meta/")):
            continue  # non-tree world/meta file
        _seg = _rel.split("/", 1)[0]
        if _seg.endswith(".md"):
            _seg = _seg[:-3]
        if _seg:
            known_l1.add(_seg)
    _md_ref_re = re.compile(r"`([^`\n]+?\.md)`")
    for key, node in nodes.items():
        file_path = node.get("file")
        if not file_path:
            continue
        body_abs = str(resolve_file_path(file_path))
        if not _path_exists_longsafe(body_abs):
            # Mirror the physical-file check's prefix tolerance before giving up.
            if not file_path.startswith(("world/", "meta/")):
                for _alt in (str(WORLD_DIR / file_path),
                             str(WORLD_DIR / "knowledge" / "tree" / file_path)):
                    if _path_exists_longsafe(_alt):
                        body_abs = _alt
                        break
            if not _path_exists_longsafe(body_abs):
                continue  # missing body — fail-open (validate warns separately)
        try:
            with open(body_abs, "r", encoding="utf-8") as _bf:
                body = _bf.read()
        except (OSError, UnicodeDecodeError):
            continue  # unreadable body — fail-open, never abort
        seen_refs = set()
        for _m in _md_ref_re.finditer(body):
            ref = _m.group(1).strip()
            if ref in seen_refs:
                continue
            seen_refs.add(ref)
            # Skip illustrative/abbreviated paths: a literal '...' ellipsis (or
            # its unicode form, U+2026) is a prose placeholder for omitted path
            # segments, not a real target ( live-validation finding).
            if "..." in ref or "…" in ref:
                continue
            if ref.startswith("world/knowledge/tree/"):
                rel = ref[len("world/knowledge/tree/"):]
            elif ref.split("/", 1)[0] in known_l1:
                rel = ref
            else:
                continue  # not a tree-node reference — out of scope
            yield (key, ref, rel, body_abs)


def validate_tree(tree):
    """Check parent-child consistency and field completeness.
    Returns {valid: bool, errors: [...], warnings: [...]}."""
    nodes = tree.get("nodes", {})
    errors = []
    warnings = []

    for key, node in nodes.items():
        # Check parent reference
        parent = node.get("parent")
        if parent is not None:
            if parent not in nodes:
                errors.append("Node '{}' references non-existent parent '{}'".format(key, parent))
            else:
                parent_children = nodes[parent].get("children", [])
                if key not in parent_children:
                    errors.append("Node '{}' claims parent '{}', but parent doesn't list it as child".format(key, parent))

        # Check children references
        children = node.get("children", [])
        for child in children:
            if child not in nodes:
                errors.append("Node '{}' lists non-existent child '{}'".format(key, child))
            else:
                child_parent = nodes[child].get("parent")
                if child_parent != key:
                    errors.append("Node '{}' lists child '{}', but child's parent is '{}'".format(key, child, child_parent))

        # Check child_count consistency
        child_count = node.get("child_count")
        if child_count is not None and child_count != len(children):
            errors.append("Node '{}' has child_count={} but {} children listed".format(key, child_count, len(children)))

        # Check node_type consistency (): a stored node_type must
        # match the canonical derivation (interior if children else leaf).
        # apply_defaults DERIVES node_type when ABSENT but does NOT mask a
        # PRESENT-but-wrong value on reads, so validate is the right surface
        # for the present-but-wrong case. Symmetric to the child_count ERROR
        # above — both assert that a stored field matches the actual node
        # structure. Legacy 'branch'/'fact' values (24 normalized 2026-06-16)
        # surface here as wrong-value errors if they ever reappear.
        node_type = node.get("node_type")
        if node_type is not None:
            expected_type = "interior" if children else "leaf"
            if node_type != expected_type:
                errors.append("Node '{}' has node_type='{}' but {} children listed (expected '{}')".format(
                    key, node_type, len(children), expected_type))

        # Check depth consistency
        if parent is not None and parent in nodes:
            parent_depth = nodes[parent].get("depth", 0)
            node_depth = node.get("depth", 0)
            if node_depth != parent_depth + 1:
                errors.append("Node '{}' depth={} but parent '{}' depth={} (expected {})".format(
                    key, node_depth, parent, parent_depth, parent_depth + 1))

        # Check missing default fields
        if "article_count" not in node:
            warnings.append("Node '{}' missing 'article_count' (default: 0)".format(key))
        if "growth_state" not in node:
            warnings.append("Node '{}' missing 'growth_state' (default: stable)".format(key))
        if "node_type" not in node:
            expected = "interior" if children else "leaf"
            warnings.append("Node '{}' missing 'node_type' (default: {})".format(key, expected))
        # Validate optional maintain_exempt field (): a list (or bare
        # string) of known maintenance actions. Unknown/malformed values silently
        # fail to exempt in the candidate detectors, so surface them here as a
        # warning rather than letting a typo become an invisible no-op.
        me = node.get("maintain_exempt")
        if me is not None:
            if isinstance(me, str):
                me_set = {me}
            elif isinstance(me, (list, tuple, set)):
                me_set = set(me)
            else:
                me_set = None
            if me_set is None:
                warnings.append("Node '{}' has malformed 'maintain_exempt' (expected list of actions, got {})".format(key, type(me).__name__))
            else:
                unknown = me_set - MAINTAIN_EXEMPT_ACTIONS
                if unknown:
                    warnings.append("Node '{}' maintain_exempt has unknown action(s) {} (valid: {})".format(key, sorted(unknown), sorted(MAINTAIN_EXEMPT_ACTIONS)))

    # --- Physical-logical sync checks ---

    # Check physical file existence for each node
    for key, node in nodes.items():
        file_path = node.get("file")
        if not file_path:
            continue  # root node has file: null
        abs_path = str(resolve_file_path(file_path))
        # Tolerate legacy storage where 'file' lacks the 'world/' prefix: also
        # try WORLD_DIR-rooted variants before reporting missing. This prevents
        # spurious warnings on files that exist but have stale path prefixes in
        # the YAML. The canonical fix is to repair the YAML entry, but the
        # validator should not double-report during the transition window.
        if not _path_exists_longsafe(abs_path):
            if not file_path.startswith(("world/", "meta/")):
                alt1 = str(WORLD_DIR / file_path)
                alt2 = str(WORLD_DIR / "knowledge" / "tree" / file_path)
                if _path_exists_longsafe(alt1) or _path_exists_longsafe(alt2):
                    continue  # found under a prefix — don't warn
            warnings.append("Node '{}' references file '{}' which does not exist on disk".format(key, file_path))

    # --- Node-body dangling cross-reference check () ---
    # Walk every backtick-quoted tree-node .md reference in every node body
    # (shared iterator _iter_body_md_refs — also drives tree-inbound-ref-fix.py's
    # post-reparent repair, ) and warn when the target is missing on
    # disk. When a node is relocated, other nodes whose body referenced the old
    # path dangle here; that class never surfaced before this check because no
    # validate read node bodies (root cause of the  / 
    # incidents — one relocation left 6 inbound refs across 5 files). rb-8: treat
    # every cross-reference as a positive-state assertion; probe target existence.
    tree_root = WORLD_DIR / "knowledge" / "tree"
    for _key, _ref, _rel, _body_abs in _iter_body_md_refs(nodes):
        if not _path_exists_longsafe(str(tree_root / _rel)):
            warnings.append(
                "Node '{}' body references tree node '{}' which does not exist on disk".format(_key, _ref))

    # --- Retired front-matter key census () ---
    # T21 removes retired keys (`parent:`) on every Edit/Write, but a Bash or
    # script write bypasses T21 (guard-1162), so a carrier that slipped past it
    # surfaces here. Remove with core/scripts/tree-retired-fm-keys.py --apply.
    from _tree_fm_retired import find_retired_fm_keys
    for key, node in nodes.items():
        file_path = node.get("file")
        if not file_path:
            continue
        try:
            with open(resolve_file_path(file_path), "r", encoding="utf-8",
                      errors="replace") as fh:
                retired = find_retired_fm_keys(fh.read())
        except OSError:
            continue  # a missing body is already reported by the existence check
        if retired:
            warnings.append("Node '{}' front matter carries retired key(s) {} "
                            "(g-115-11490)".format(key, ", ".join(retired)))

    # Check for orphan .md files (exist on disk but have no _tree.yaml entry)
    tree_dir = str(WORLD_DIR / "knowledge" / "tree")
    if os.path.isdir(tree_dir):
        # Build the reference set using _canonical_path_key so Windows paths
        # at or beyond MAX_PATH (260 chars) — where resolve_file_path returns
        # a `\\\\?\\`-prefixed Path from _longpath_safe, but os.walk returns
        # the raw form — compare equal. See _canonical_path_key.
        referenced_files = set()
        for key, node in nodes.items():
            fp = node.get("file")
            if not fp:
                continue
            referenced_files.add(_canonical_path_key(resolve_file_path(fp)))
            if not fp.startswith(("world/", "meta/")):
                referenced_files.add(_canonical_path_key(WORLD_DIR / fp))
                referenced_files.add(_canonical_path_key(WORLD_DIR / "knowledge" / "tree" / fp))
        for dirpath, dirnames, filenames in os.walk(tree_dir):
            # Skip .archive/ directories — intentionally retained historical snapshots
            # that should not count as orphans. Mutate dirnames in-place to prevent
            # os.walk from descending into them.
            dirnames[:] = [d for d in dirnames if d != ".archive"]
            for fname in filenames:
                if not fname.endswith(".md") or fname.startswith("_"):
                    continue
                full_path = os.path.normpath(os.path.join(dirpath, fname))
                if _canonical_path_key(full_path) not in referenced_files:
                    # : retired-tombstone files are documented state
                    # (moved-node stale twins; S3 DeleteObject is IAM-denied,
                    # so tombstone-overwrite is the retirement terminal state)
                    # — not orphans. Only unreferenced files reach this open,
                    # and tombstones are ~1 KiB, so the check stays cheap.
                    try:
                        with open(full_path, "r", encoding="utf-8",
                                  errors="replace") as fh:
                            if "status: retired-tombstone" in fh.read(400):
                                continue
                    except OSError:
                        pass
                    rel = os.path.relpath(full_path, str(WORLD_DIR)).replace("\\", "/")
                    warnings.append("Orphan file 'world/{}' exists on disk but has no _tree.yaml entry".format(rel))

    # Check directory structure for interior nodes
    for key, node in nodes.items():
        if not node.get("children"):
            continue  # leaf, no directory expected
        file_path = node.get("file")
        if not file_path:
            continue
        abs_path = str(resolve_file_path(file_path))
        expected_dir = abs_path[:-3] if abs_path.endswith(".md") else abs_path
        if not os.path.isdir(expected_dir):
            virtual_dir = file_path[:-3] if file_path.endswith(".md") else file_path
            warnings.append("Interior node '{}' expected directory '{}/' but it does not exist".format(key, virtual_dir))

    # --- K=D=4 retrieval-locality advisory () ---
    # Per Zhong et al. (PRL 134:237402, 2025): random-tree recall is bounded by
    # K=4 children, D=4 retrieval depth, saturating at K^(D-1)=64 leaves under
    # any retrieval entry point. This block is ADVISORY (report-mode-first per
    # the  HYBRID decision, board msg-20260619-075228-bravo-086): it
    # emits violation counts + a decompose/regroup SIGNAL in a `locality` key
    # and appends only SUMMARY warnings (never errors) — so `valid` stays true
    # and `tree --validate` exits 0 (never blocks writes). Existing depth-5..8
    # nodes are GRANDFATHERED: the D count is reported for visibility, not as an
    # action item; only NEW depth/fan-out growth is constrained, at maintain
    # time via the structural candidate functions.
    try:
        k_max = _config_k_max()
        d_retrieval = _config_d_retrieval()
        leaf_cap = _config_leaf_cap()
    except (KeyError, TypeError):
        # Config missing the locality keys — skip the advisory rather than
        # break structural validation (fail-open; the rest of validate stands).
        k_max = d_retrieval = leaf_cap = None

    locality = None
    if k_max is not None:
        leaf_counts = _subtree_leaf_counts(nodes)
        k_viol = []      # nodes with > k_max children (regroup)
        d_count = 0      # nodes deeper than d_retrieval (grandfathered)
        d_by_depth = {}
        max_depth_seen = 0
        leaf_viol = []   # non-root nodes whose subtree exceeds leaf_cap (decompose)
        for key, node in nodes.items():
            nchild = len(node.get("children", []))
            if nchild > k_max:
                k_viol.append({"key": key, "children": nchild})
            depth = node.get("depth", 0)
            if depth > max_depth_seen:
                max_depth_seen = depth
            if depth > d_retrieval:
                d_count += 1
                d_by_depth[depth] = d_by_depth.get(depth, 0) + 1
            # Root (depth 0) holds every leaf and is the routing index, not a
            # retrieval entry point — exclude it from the leaf-cap signal.
            if depth >= 1 and leaf_counts.get(key, 0) > leaf_cap:
                leaf_viol.append({"key": key, "leaves": leaf_counts[key]})

        k_viol.sort(key=lambda v: v["children"], reverse=True)
        leaf_viol.sort(key=lambda v: v["leaves"], reverse=True)

        if k_viol and leaf_viol:
            signal = "decompose+regroup"
        elif leaf_viol:
            signal = "decompose"
        elif k_viol:
            signal = "regroup"
        else:
            signal = "ok"

        locality = {
            "k_max": k_max,
            "d_retrieval": d_retrieval,
            "leaf_cap": leaf_cap,
            "max_depth": max_depth_seen,
            "k_violations": {"count": len(k_viol), "worst": k_viol[:10]},
            "d_violations": {"count": d_count,
                             "by_depth": {str(k): v for k, v in sorted(d_by_depth.items())},
                             "grandfathered": True},
            "leaf_violations": {"count": len(leaf_viol), "worst": leaf_viol[:10]},
            "signal": signal,
        }
        # Summary warnings (advisory — never errors). One line per violation
        # class that fired, naming the worst offender so the signal is
        # actionable without parsing the full `locality` dict.
        if k_viol:
            warnings.append(
                "K=D=4 locality: {} node(s) exceed {} children (worst: '{}' with {}) — regroup under <={} intermediates".format(
                    len(k_viol), k_max, k_viol[0]["key"], k_viol[0]["children"], k_max))
        if leaf_viol:
            warnings.append(
                "K=D=4 locality: {} retrieval-subtree(s) exceed {} leaves (worst: '{}' with {}) — decompose to restore retrieval locality".format(
                    len(leaf_viol), leaf_cap, leaf_viol[0]["key"], leaf_viol[0]["leaves"]))
        if d_count:
            # Grandfathered — single informational line, no per-node spam.
            warnings.append(
                "K=D=4 locality: {} node(s) deeper than D_retrieval={} (max depth {}) — GRANDFATHERED (advisory; new depth growth constrained at maintain time)".format(
                    d_count, d_retrieval, max_depth_seen))

    return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings, "locality": locality}


# ---------------------------------------------------------------------------
# L1 pick logging (S9) — captures the implicit-taxonomy decision every tree
# write makes. Append-only JSONL at meta/l1-pick-log.jsonl. Consumed by
# l1-skew-check.py and /fresh-eyes-tree. Fail-open: a logging error MUST NOT
# block the tree write that just succeeded.
# Implementation lives in _l1_pick.py (SSOT, ) so the daemon
# tree-write endpoints share it — the CLI wrappers below keep the original
# names/signatures for the 3 call sites (cmd_add_child, cmd_batch,
# cmd_reparent).
# ---------------------------------------------------------------------------
from _l1_pick import (  # noqa: E402
    get_l1_for_node as _get_l1_for_node,
    append_l1_pick_log as _l1_append,
    log_l1_pick as _l1_log,
)

# tree_growth_log SSOT () — same split-brain reason as _l1_pick
# above: the daemon batch/reparent branches import these very functions, so
# the structural-op log cannot be written on one path and skipped on the
# other. See _growth_log.py for the measured finding (there was never a
# script writer for DECOMPOSE; the log's 8 frozen rows are prose residue).
from _growth_log import (  # noqa: E402
    record_batch as _growth_record_batch,
    record_reparent as _growth_record_reparent,
)


def _append_l1_pick_log(target_node, l1, decision_type, source, reason):
    """Append one L1 pick log entry (CLI form: META_DIR + env identity). Fail-open."""
    _l1_append(META_DIR, target_node, l1, decision_type,
               source=source, reason=reason,
               agent=os.environ.get("MIND_AGENT", "").strip() or None,
               session_id=os.environ.get("MIND_SID", "").strip() or None)


def _log_l1_pick_for_key(key, decision_type, source=None, reason=None):
    """Resolve L1 for a freshly-written node and append a pick log entry.

    Reads the tree fresh (outside any lock). Fail-open — never raises.
    Used by cmd_add_child, cmd_batch (per add-child op), and cmd_reparent.
    """
    try:
        tree = read_tree()
        nodes = tree.get("nodes", {}) if isinstance(tree, dict) else {}
        _l1_log(nodes, META_DIR, key, decision_type, source=source, reason=reason,
                agent=os.environ.get("MIND_AGENT", "").strip() or None,
                session_id=os.environ.get("MIND_SID", "").strip() or None)
    except Exception as e:
        print("[l1-pick-log] WARN: " + str(e), file=sys.stderr)


def _compute_by_l1_stats(nodes):
    """Per-L1 distribution breakdown (S1).

    Each L1 = a depth==1 node. Every descendant (including the L1 itself)
    contributes to its L1's bucket. Root (depth==0) is excluded. Nodes whose
    ancestor walk doesn't reach an L1 are bucketed under `_orphan`.

    Per-L1 metrics:
      total_nodes, leaf_count, interior_count: structural mass
      total_retrieval_count: aggregate retrieval volume from `retrieval_count`
      total_times_helpful, total_times_noise: utility signal aggregates
      mean_confidence: mean of nodes with numeric confidence (None if zero)
      capability_mass: dict of capability_level → node count (with "unset")
    """
    l1_keys = [k for k, n in nodes.items() if n.get("depth") == 1]

    def _new_bucket():
        return {
            "total_nodes": 0,
            "leaf_count": 0,
            "interior_count": 0,
            "total_retrieval_count": 0,
            "total_times_helpful": 0,
            "total_times_noise": 0,
            "confidence_sum": 0.0,
            "confidence_count": 0,
            "capability_mass": {
                "EXPLORE": 0, "CALIBRATE": 0, "EXPLOIT": 0,
                "MASTER": 0, "unset": 0,
            },
        }

    buckets = {l1: _new_bucket() for l1 in l1_keys}
    orphan_bucket = _new_bucket()
    saw_orphans = False

    for key, node in nodes.items():
        if node.get("depth") == 0:
            continue
        l1 = _get_l1_for_node(nodes, key)
        if l1 and l1 in buckets:
            bucket = buckets[l1]
        else:
            bucket = orphan_bucket
            saw_orphans = True

        bucket["total_nodes"] += 1
        if node.get("children", []):
            bucket["interior_count"] += 1
        else:
            bucket["leaf_count"] += 1

        rc = node.get("retrieval_count", 0)
        if isinstance(rc, (int, float)):
            bucket["total_retrieval_count"] += int(rc)
        th = node.get("times_helpful", 0)
        if isinstance(th, (int, float)):
            bucket["total_times_helpful"] += int(th)
        tn = node.get("times_noise", 0)
        if isinstance(tn, (int, float)):
            bucket["total_times_noise"] += int(tn)

        conf = node.get("confidence")
        if isinstance(conf, (int, float)):
            bucket["confidence_sum"] += float(conf)
            bucket["confidence_count"] += 1

        cap = node.get("capability_level") or "unset"
        if cap not in bucket["capability_mass"]:
            cap = "unset"
        bucket["capability_mass"][cap] += 1

    def _finalize(b):
        if b["confidence_count"]:
            b["mean_confidence"] = round(
                b["confidence_sum"] / b["confidence_count"], 4)
        else:
            b["mean_confidence"] = None
        b.pop("confidence_sum")
        b.pop("confidence_count")
        return b

    out = {l1: _finalize(b) for l1, b in buckets.items()}
    if saw_orphans:
        out["_orphan"] = _finalize(orphan_bucket)
    return out


def parse_value(value_str):
    """Parse a string value into the appropriate Python type.

    Booleans and null are case-insensitive. Pre-2026-05-07 only the
    lowercase YAML forms were accepted, so a shell caller passing
    `--set node field True` would silently get the string "True"
    written to the field instead of Python True. The case-insensitive
    match covers `True`, `TRUE`, `False`, `FALSE`, `Null`, `NULL`,
    and `None` / `NONE`.
    """
    lowered = value_str.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered == "null" or lowered == "none":
        return None
    if value_str == "[]":
        return []
    # Try JSON parse for complex values
    if value_str.startswith("{") or value_str.startswith("["):
        try:
            return json.loads(value_str)
        except json.JSONDecodeError:
            pass
    # Try int
    try:
        return int(value_str)
    except ValueError:
        pass
    # Try float
    try:
        return float(value_str)
    except ValueError:
        pass
    return value_str


# ---------------------------------------------------------------------------
# Read subcommands
# ---------------------------------------------------------------------------

def _meta_session_count():
    """aspirations-meta session_count as an int, or None when unreadable."""
    try:
        with open(WORLD_DIR / "aspirations-meta.json", "r", encoding="utf-8") as f:
            count = json.load(f).get("session_count")
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return count if isinstance(count, int) and not isinstance(count, bool) else None


# /tree maintain's scans in one read (LLM-reduction item 400). maintain.md had
# the model run four scans, read the whole index for SPLIT's `ready_to_split`
# nodes and SPROUT's `unmapped_categories`, and work out the backlog and stop
# caps from tree.yaml by hand. get_maintain_plan composes the existing
# detectors unchanged and prints raw facts; which candidate to split, sprout,
# merge or distill stays with the model.
MAINTAIN_MODES = ("standard", "backlog", "stop")
MAINTAIN_CAP_OPS = ("decompose", "redistribute", "distill", "split", "sprout",
                    "merge", "prune", "retire")
#: The standard caps tree.yaml sets; the other ops have none outside stop mode.
_MAINTAIN_STANDARD_CAPS = {
    "decompose": ("config", "max_decompose_per_invocation"),
    "redistribute": ("config", "max_redistribute_per_invocation"),
    "distill": ("pruning", "max_distill_per_invocation"),
}
#: maintain.md --backlog: standard x 1.5 (ceil), bounded by modifiable.<key>.max.
_MAINTAIN_BACKLOG_FACTOR = 1.5
#: The config numbers SPLIT and SPROUT cite (depth guard, fan-out, child size).
_MAINTAIN_LIMITS = ("D_max", "K_max", "split_threshold", "min_articles_per_child")


def _maintain_plan_caps(cfg, mode):
    """Return ({op: cap row}, [error]) for `mode` from the merged tree config.

    A row is {cap, source}; backlog rows add the arithmetic's inputs. `cap:
    null` with `source: null` means tree.yaml sets no cap for that op in that
    mode. A missing or non-integer value is an error, never a null cap.
    """
    errors = []

    def num(*path):
        node = cfg
        for part in path:
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, bool) or not isinstance(node, int):
            errors.append("%s is %r, not an integer" % (".".join(path), node))
            return None
        return node

    caps = {}
    for op in MAINTAIN_CAP_OPS:
        if mode == "stop":
            key = "max_%s_per_invocation" % op
            caps[op] = {"cap": num("stop_mode_caps", key),
                        "source": "stop_mode_caps." + key}
            continue
        if op not in _MAINTAIN_STANDARD_CAPS:
            caps[op] = {"cap": None, "source": None}
            continue
        section, key = _MAINTAIN_STANDARD_CAPS[op]
        standard = num(section, key)
        row = {"cap": standard, "source": "%s.%s" % (section, key)}
        if mode == "backlog":
            ceiling = num("modifiable", key, "max")
            elevated = (math.ceil(standard * _MAINTAIN_BACKLOG_FACTOR)
                        if standard is not None else None)
            row.update(cap=(min(elevated, ceiling)
                            if None not in (elevated, ceiling) else None),
                       standard=standard, standard_x1_5_ceil=elevated,
                       modifiable_max=ceiling)
        caps[op] = row
    return caps, errors


def _maintain_split_rows(tree):
    """Nodes whose growth_state is ready_to_split, with the depths SPLIT's guard reads."""
    nodes = tree.get("nodes", {})
    rows = []
    for key, node in nodes.items():
        if node.get("growth_state") != "ready_to_split":
            continue
        parent = node.get("parent")
        parent_node = nodes.get(parent) if parent else None
        rows.append({"key": key, "file": node.get("file", ""),
                     "depth": node.get("depth", 0),
                     "parent": parent,
                     "parent_depth": (parent_node.get("depth", 0)
                                      if isinstance(parent_node, dict) else None),
                     "article_count": node.get("article_count") or 0,
                     "child_count": len(node.get("children") or [])})
    return rows


def _maintain_sprout_list(tree):
    """`_tree.yaml` unmapped_categories; absent is empty, any other shape raises."""
    unmapped = tree.get("unmapped_categories")
    if unmapped is None:
        return []
    if not isinstance(unmapped, list):
        raise ValueError("unmapped_categories is %s, not a list"
                         % type(unmapped).__name__)
    return unmapped


def get_maintain_plan(tree, cfg, mode="standard", include_skipped=False,
                      current_session=None):
    """Return every /tree maintain op's candidates and `mode`'s caps.

    `cfg` is the merged tree config (_merged_config()). The candidate keys are
    the detectors' own outputs, unchanged: decompose, redistribute, distill
    (get_*_candidates), shrink (get_shrink_candidates: merge, prune, retire,
    review), plus split (ready_to_split nodes) and sprout (unmapped_categories).
    A part that cannot be read comes back as null beside `<part>_error`, never
    as an empty list: an empty list means scanned and empty.
    """
    if mode not in MAINTAIN_MODES:
        raise ValueError("mode must be one of %s, got %r"
                         % (", ".join(MAINTAIN_MODES), mode))
    plan = {"mode": mode}
    caps, cap_errors = _maintain_plan_caps(cfg, mode)
    plan["caps"] = caps
    if cap_errors:
        plan["caps_error"] = "; ".join(cap_errors)
    config = cfg.get("config") if isinstance(cfg, dict) else None
    config = config if isinstance(config, dict) else {}
    plan["limits"] = {k: config.get(k) for k in _MAINTAIN_LIMITS}
    missing = [k for k, v in plan["limits"].items() if v is None]
    if missing:
        plan["limits_error"] = "config has no " + ", ".join(missing)
    scans = (
        ("decompose", lambda: get_decompose_candidates(
            tree, include_skipped=include_skipped)),
        ("redistribute", lambda: get_redistribute_candidates(
            tree, include_skipped=include_skipped)),
        ("distill", lambda: get_distill_candidates(
            tree, include_skipped=include_skipped)),
        ("shrink", lambda: get_shrink_candidates(
            tree, include_skipped=include_skipped,
            current_session=current_session)),
        ("split", lambda: _maintain_split_rows(tree)),
        ("sprout", lambda: _maintain_sprout_list(tree)),
    )
    for name, scan in scans:
        try:
            plan[name] = scan()
        except Exception as e:  # noqa: BLE001 -- one failed scan, reported
            plan[name] = None
            plan[name + "_error"] = "%s: %s" % (type(e).__name__, e)
    return plan


#: Rows printed per list. The fleet's index gives over 5,000 candidate rows (2.7 MB), and a
#: Bash output is cut at about 30,000 characters, which hid every list after `distill`.
_MAINTAIN_PRINT_ROWS = 10


def _maintain_plan_print(plan, rows=_MAINTAIN_PRINT_ROWS):
    """The plan as printed: `counts` holds every list's full length, each list its first `rows`."""
    counts = {}

    def cut(value, name):
        if isinstance(value, list):
            counts[name] = len(value)
            return value[:rows]
        if isinstance(value, dict) and name in ("decompose", "redistribute", "distill", "shrink"):
            return {k: cut(v, name + "." + k) for k, v in value.items()}
        return value

    out = {k: cut(v, k) for k, v in plan.items()}
    head = ("mode", "caps", "limits", "split", "sprout")
    return {**{k: out[k] for k in head}, "counts": counts,
            **{k: v for k, v in out.items() if k not in head}}


def _cmd_maintain_plan(args):
    """`tree-read.sh --maintain-plan`: exit 2 on any part that could not be read.

    An unreadable tree or tree config prints nothing on stdout. A failed part
    prints the plan with that part null and its `<part>_error`, then exits 2.
    """
    try:
        tree = safe_read_tree()
    except ValueError:  # undecodable bytes: safe_read_tree lets it through
        tree = None
    if tree is None:
        print("Tree unreadable: " + _tree_path(), file=sys.stderr)
        sys.exit(2)
    try:
        cfg = _merged_config()
    except Exception as e:  # noqa: BLE001 -- any read failure is exit 2
        cfg = e
    if not isinstance(cfg, dict):
        print("Config unreadable: %s: %s" % (TREE_CONFIG, cfg), file=sys.stderr)
        sys.exit(2)
    plan = get_maintain_plan(
        tree, cfg, mode=getattr(args, "mode", None) or "standard",
        include_skipped=getattr(args, "include_skipped", False),
        current_session=_meta_session_count())
    print(json.dumps(_maintain_plan_print(plan), indent=2, ensure_ascii=False))
    errors = sorted(k for k in plan if k.endswith("_error"))
    if errors:
        print("Plan incomplete: " + ", ".join(errors), file=sys.stderr)
        sys.exit(2)


def cmd_read(args):
    if getattr(args, "maintain_plan", False):
        _cmd_maintain_plan(args)
        return
    if getattr(args, "shrink_candidates", False):
        # Exit 2, not read_tree's 1: an unreadable tree or tree.yaml must not
        # read as "no candidates" (get_shrink_candidates' contract).
        try:
            tree = safe_read_tree()
        except ValueError:  # undecodable bytes: safe_read_tree lets it through
            tree = None
        if tree is None:
            print("Tree unreadable: " + _tree_path(), file=sys.stderr)
            sys.exit(2)
        try:
            result = get_shrink_candidates(
                tree, op=getattr(args, "op", None),
                include_skipped=getattr(args, "include_skipped", False),
                current_session=_meta_session_count())
        except ShrinkConfigError as e:
            print("Config unreadable: " + str(e), file=sys.stderr)
            sys.exit(2)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    tree = read_tree()

    if args.node:
        node = get_node(tree, args.node)
        out = apply_defaults(node)
        out["key"] = args.node
        # What the level rests on: computed on every read, never stored
        # (). MIRRORED in mind_api/src/world/tree_read.py.
        # : fed= is the registry answer — a node whose accuracy
        # figures no category feeds any more reads unattributed.
        from tree_match import level_basis, registry_fed_nodes
        out["level_basis"] = level_basis(node, key=args.node,
                                         fed=registry_fed_nodes(WORLD_DIR, tree.get("nodes", {})))
        print(json.dumps(out, indent=2, ensure_ascii=False))

    elif args.path:
        node = get_node(tree, args.path)
        print(node.get("file", ""))

    elif args.ancestors:
        chain = walk_ancestors(tree, args.ancestors)
        print(json.dumps(chain, indent=2, ensure_ascii=False))

    elif args.children:
        result = get_children(tree, args.children)
        # : every listed node carries the same level-basis label the
        # --node read prints, computed at read time, never stored.
        # : fed= is the registry answer (one read for the whole listing).
        from tree_match import level_basis, registry_fed_nodes
        fed = registry_fed_nodes(WORLD_DIR, tree.get("nodes", {}))
        for child in result:
            child["level_basis"] = level_basis(child, key=child.get("key"), fed=fed)
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.leaves:
        result = get_all_leaves(tree)
        from tree_match import level_basis, registry_fed_nodes
        fed = registry_fed_nodes(WORLD_DIR, tree.get("nodes", {}))
        for leaf in result:
            leaf["level_basis"] = level_basis(leaf, key=leaf.get("key"), fed=fed)
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.leaves_under:
        result = get_leaves_under(tree, args.leaves_under)
        from tree_match import level_basis, registry_fed_nodes
        fed = registry_fed_nodes(WORLD_DIR, tree.get("nodes", {}))
        for leaf in result:
            leaf["level_basis"] = level_basis(leaf, key=leaf.get("key"), fed=fed)
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.stats:
        result = compute_stats(tree, by_l1=getattr(args, "by_l1", False))
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.child_path:
        if len(args.child_path) != 2:
            print("--child-path requires exactly 2 args: <parent-key> <slug>", file=sys.stderr)
            sys.exit(1)
        parent_key, slug = args.child_path
        parent_node = get_node(tree, parent_key)
        path = compute_child_path(parent_node.get("file", ""), slug)
        print(path)

    elif args.validate:
        result = validate_tree(tree)
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.decompose_candidates:
        # Structural trigger (): subtree-leaves > leaf_cap. The legacy
        # --threshold line-count arg no longer applies to decompose candidates.
        result = get_decompose_candidates(
            tree,
            include_skipped=getattr(args, "include_skipped", False),
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.redistribute_candidates:
        # Structural trigger (): children > K_max. The legacy
        # --threshold line-count arg no longer applies to regroup candidates.
        result = get_redistribute_candidates(
            tree,
            include_skipped=getattr(args, "include_skipped", False),
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.find:
        from tree_match import find_nodes
        entity_index = tree.get("entity_index", {})
        result = find_nodes(args.find, tree["nodes"], entity_index,
                            top=args.top, leaf_only=args.leaf_only)
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.active_content:
        if "," in args.active_content:
            _cmd_active_content_rows(tree, args.active_content)
        else:  # one key: the single object, unchanged
            result = get_active_content(tree, args.active_content)
            print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.distill_candidates:
        result = get_distill_candidates(
            tree,
            include_skipped=getattr(args, "include_skipped", False),
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.debt:
        # : the single code-derived tree-debt number. The prose
        # predicate sites (aspirations-loop-digest.md Phase 8.7/8.8,
        # aspirations-consolidate Step 6, /tree SKILL backlog trigger) used to
        # hand-sum candidate lists; they consume THIS output instead.
        # `total` is ACTIONABLE debt (bare low_utility excluded) — the number
        # the auto-backlog predicate and post_run_debt use; the raw candidate
        # population stays visible under raw_*.
        # : `owned_by_open` / `unowned_actionable` split `total`
        # into the rows a standard /tree maintain pass is licensed to CITE
        # (strongest-form OWNERSHIP: owner_match == "title" and owner_open —
        # a description-match open owner may be a census goal that does not
        # carry the drain, so it is NOT counted) and the rows the pass must
        # ACT on (decompose rows count as unowned: the owner join is scoped
        # to read-cap distill rows, and the floor's fail direction is toward
        # firing). The Phase 8.8 debt-floor arm compares against
        # `unowned_actionable`; `total`, the backlog predicate and
        # post_run_debt are unchanged.
        # : `excluded_*` take two more groups out of
        # `unowned_actionable`: proactive read-cap rows still BELOW the cap
        # (exempt by a recorded distill judgment, or not) are early flags, not
        # unreadable nodes, and the cadence arm still sweeps them. Rows at or
        # above the cap count whether exempt or not. total = owned_by_open +
        # excluded_exempt_under_cap + excluded_proactive_under_cap +
        # unowned_actionable; each group is its own count and `total` keeps
        # the full population.
        distill_c = get_distill_candidates(tree)
        decompose_c = get_decompose_candidates(tree)
        actionable = actionable_distill_count(distill_c)
        owned_open = owned_open_distill_count(distill_c)
        excl = floor_excluded_distill_counts(distill_c)
        excluded = excl["exempt_under_cap"] + excl["proactive_under_cap"]
        threshold = yaml.safe_load(
            (CONFIG_DIR / "tree.yaml").read_text(encoding="utf-8")
        )["tree_debt_check"]["debt_threshold"]
        result = {
            "total": actionable + len(decompose_c),
            "decompose": len(decompose_c),
            "distill_actionable": actionable,
            "raw": {
                "distill": len(distill_c),
                "distill_low_utility": len(distill_c) - actionable,
            },
            "owned_by_open": owned_open,
            "excluded_exempt_under_cap": excl["exempt_under_cap"],
            "excluded_proactive_under_cap": excl["proactive_under_cap"],
            "excluded_max_est_tokens": excl["max_est_tokens"],
            "unowned_actionable": (
                actionable + len(decompose_c) - owned_open - excluded),
            "threshold": threshold,
            "backlog_trigger": threshold * 3,
            "backlog_armed": actionable + len(decompose_c) > threshold * 3,
            "cleared": actionable + len(decompose_c) <= threshold,
        }
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.maintenance:
        # Single-source-of-truth read path for the maintenance cadence block.
        # Callers (aspirations Phase 8.8) depend on this — DO NOT shadow with
        # a working-memory mirror. See 2026-04-18 Option A cleanup.
        result = tree.get("maintenance") or {}
        print(json.dumps(result, indent=2, ensure_ascii=False))

    elif args.summary:
        nodes = tree.get("nodes", {})
        compact = {}
        for key, node in nodes.items():
            compact[key] = {
                "file": node.get("file", ""),
                "summary": node.get("summary", ""),
                "depth": node.get("depth", 0),
                "capability_level": node.get("capability_level", ""),
                "confidence": node.get("confidence"),
                # last_updated + article_count: consumed by strategic-scan S2
                # (knowledge-frontier staleness/thin detection). Both fields
                # exist on every node; omitting them here left S2a/S2b dead.
                # .
                "last_updated": node.get("last_updated"),
                "article_count": node.get("article_count", 0),
                # retrieval_count + utility_ratio: same defect as last_updated /
                # article_count above, one consumer over. The tree index carries
                # both on every node; dropping them from this projection made a
                # RETIRE-style scan written as `.get("retrieval_count") or 0`
                # default the WHOLE population to zero — and zero IS the RETIRE
                # trigger. Measured on prod 2026-08-30: 195 of 195 childless
                # leaves reported eligible for a DESTRUCTIVE archive when the
                # true count was ONE (194/195 were nonzero in the index). Only
                # the body-read gate stopped it.
                # Do NOT "fix" this by telling callers to read per-node instead:
                # that costs one call per node, so it gets SAMPLED, and the
                # sampled answer (n=25 -> "zero candidates") was ALSO wrong while
                # reading as more authoritative for coming from the corrected
                # path. .
                "retrieval_count": node.get("retrieval_count", 0),
                "utility_ratio": node.get("utility_ratio"),
                "children": node.get("children", []),
            }
        print(json.dumps({"nodes": compact, "total": len(compact)},
                          indent=2, ensure_ascii=False))

    else:
        print("Specify a read subcommand. Use --help for options.", file=sys.stderr)
        sys.exit(1)


# ---------------------------------------------------------------------------
# Write subcommands
# ---------------------------------------------------------------------------

def cmd_update(args):
    if args.set:
        cmd_set(args)
    elif args.add_child:
        cmd_add_child(args)
    elif args.remove_child:
        cmd_remove_child(args)
    elif args.increment:
        cmd_increment(args)
    elif args.batch:
        cmd_batch(args)
    elif args.propagate:
        cmd_propagate(args)
    elif args.reconcile_capabilities:
        cmd_reconcile_capabilities(args)
    elif args.reparent:
        cmd_reparent(args)
    elif args.record_maintenance:
        cmd_record_maintenance(args)
    else:
        print("Specify an update subcommand. Use --help for options.", file=sys.stderr)
        sys.exit(1)


def cmd_record_maintenance(args):
    """Record /tree maintain completion in the top-level maintenance block.

    Invoked at the tail of the /tree maintain pseudocode. Writes:
      maintenance.last_maintain_at       — always (ISO-8601 local timestamp)
      maintenance.last_backlog_mode_at   — when --backlog-mode is set
      maintenance.last_backlog_clear_at  — auto-set when post-run debt
                                            (distill + decompose candidates)
                                            has dropped to or below
                                            tree_debt_check.debt_threshold

    Cleared state is computed here (not passed from the caller) so the
    SKILL.md pseudocode stays platform-neutral — no inline Python parsing
    of candidate JSON required.

    The maintenance block is the only cadence signal the framework has for
    "tree rebalancing actually ran." Without it, skipped consolidation steps
    are invisible until backlog compounds into structural drag.

    With --with-run-record, additionally reads a JSON blob from stdin with
    LLM-reported action-phase counts and appends a full run record to
    world/tree-maintenance-log.jsonl. The JSONL log is the instrumentation
    artifact — _tree.yaml.maintenance remains the single cadence source of
    truth. Python-side pre-filter skip counts are re-computed here (after
    the maintain run), capturing the POST-RUN candidate surface; this is
    the drain-rate signal callers will aggregate against the LLM-reported
    "actioned" counts to diagnose why the tree stays debt-heavy.
    """
    # CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    # Maintenance metadata writes can race against any other tree-modifier
    # that's also producing post-run debt counts; locked_modify_yaml holds
    # the lock so the maintenance block reflects the SAME tree snapshot the
    # debt counts were computed from. See _fileops.py.
    now = datetime.now().isoformat(timespec="seconds")

    # Auto-detect cleared state: post-run debt vs threshold.
    # No fallbacks — tree.yaml is framework-owned and must contain
    # tree_debt_check.debt_threshold. A missing config or key means the
    # framework is misconfigured; crash loudly rather than silently using
    # a defensive default (single-source-of-truth directive).
    with open(str(CONFIG_DIR / "tree.yaml"), "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    debt_threshold = cfg["tree_debt_check"]["debt_threshold"]
    with_run_record = getattr(args, "with_run_record", False)

    from _fileops import locked_modify_yaml

    captured = {
        "maintenance": None, "distill_count": 0, "decompose_count": 0,
        "distill_detail": None, "decompose_detail": None, "redistribute_detail": None,
    }

    def _do_record(tree):
        if not isinstance(tree, dict) or "nodes" not in tree:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        maintenance = tree.get("maintenance") or {}
        maintenance["last_maintain_at"] = now
        if getattr(args, "backlog_mode", False):
            maintenance["last_backlog_mode_at"] = now
        # Stop-mode cadence marker (Lane D Magic Wand #4 — small budget per /stop
        # so structural debt drains incrementally; see tree.yaml stop_mode_caps).
        # Mirrors the backlog_mode pattern above. The downstream LLM can read
        # last_stop_mode_at to surface "last drained: T" in stop reports.
        if getattr(args, "stop_mode", False):
            maintenance["last_stop_mode_at"] = now

        if with_run_record:
            distill_detail = get_distill_candidates(tree, include_skipped=True)
            decompose_detail = get_decompose_candidates(
                tree, include_skipped=True,
            )
            redistribute_detail = get_redistribute_candidates(
                tree, include_skipped=True,
            )
            distill_count = len(distill_detail["candidates"])
            decompose_count = len(decompose_detail["candidates"])
            captured["distill_detail"] = distill_detail
            captured["decompose_detail"] = decompose_detail
            captured["redistribute_detail"] = redistribute_detail
        else:
            distill_detail = get_distill_candidates(tree)
            decompose_detail = get_decompose_candidates(tree)
            distill_count = len(distill_detail)
            decompose_count = len(decompose_detail)

        # : the DEBT AGGREGATE is actionable debt. Bare `low_utility`
        # distill candidates are the over-flag class this framework's own
        # distill gate documents as not-bloat (see actionable_distill_count) —
        # they stay in the candidate list and in distill_count, but they no
        # longer gate last_backlog_clear_at or the auto-backlog predicate.
        distill_actionable = actionable_distill_count(distill_detail)
        post_debt = distill_actionable + decompose_count
        if post_debt <= debt_threshold:
            maintenance["last_backlog_clear_at"] = now

        tree["maintenance"] = maintenance
        tree["last_updated"] = date.today().isoformat()
        captured["maintenance"] = maintenance
        captured["distill_count"] = distill_count
        captured["distill_actionable"] = distill_actionable
        captured["decompose_count"] = decompose_count
        return tree

    locked_modify_yaml(_tree_path(), _do_record)
    maintenance = captured["maintenance"]
    distill_count = captured["distill_count"]
    distill_actionable = captured["distill_actionable"]
    decompose_count = captured["decompose_count"]
    post_debt = distill_actionable + decompose_count

    result = {
        "maintenance": maintenance,
        # : `total`/`cleared` are ACTIONABLE debt (bare `low_utility`
        # excluded — see actionable_distill_count). The raw population stays
        # visible in distill (raw candidate count, legacy key) and
        # distill_low_utility; nothing is hidden, the aggregate is narrowed.
        # Key insertion order is byte-compat significant (daemon mirror in
        # mind_api/src/world/tree_write.py record-maintenance) — keep in sync.
        "post_run_debt": {
            "distill": distill_count,
            "distill_actionable": distill_actionable,
            "distill_low_utility": distill_count - distill_actionable,
            "decompose": decompose_count,
            "total": post_debt,
            "threshold": debt_threshold,
            "cleared": post_debt <= debt_threshold,
        },
    }

    # --- Run-record append (opt-in via --with-run-record) ---------------
    if with_run_record:
        # Function-local import: matches the idiom at the top of the
        # read-path functions (see `from _fileops import acquire_lock, ...`).
        # _fileops has a valid Python module name — no importlib needed.
        from _fileops import locked_append_jsonl

        if sys.stdin.isatty():
            print(
                "Error: --with-run-record requires a JSON blob on stdin "
                "(mode/started_at/decompose/distill/...).",
                file=sys.stderr,
            )
            sys.exit(1)
        raw = sys.stdin.read().strip()
        if not raw:
            print(
                "Error: --with-run-record got empty stdin (expected JSON blob).",
                file=sys.stderr,
            )
            sys.exit(1)
        try:
            llm_reported = json.loads(raw)
        except json.JSONDecodeError as e:
            print("Error: --with-run-record JSON parse failed: " + str(e), file=sys.stderr)
            sys.exit(1)
        if not isinstance(llm_reported, dict):
            print(
                "Error: --with-run-record JSON must be an object (got "
                + type(llm_reported).__name__ + ").",
                file=sys.stderr,
            )
            sys.exit(1)

        def _aggregate_skip_reasons(skipped_items):
            agg = {}
            for item in skipped_items:
                reason = item.get("skip_reason", "unknown")
                agg[reason] = agg.get(reason, 0) + 1
            return agg

        decompose_detail = captured["decompose_detail"]
        distill_detail = captured["distill_detail"]
        redistribute_detail = captured["redistribute_detail"]
        pre_filter = {
            "decompose": {
                "candidates_in": len(decompose_detail["candidates"]),
                "skipped_by_reason": _aggregate_skip_reasons(decompose_detail["skipped"]),
            },
            "distill": {
                "candidates_in": len(distill_detail["candidates"]),
                "skipped_by_reason": _aggregate_skip_reasons(distill_detail["skipped"]),
            },
            "redistribute": {
                "candidates_in": len(redistribute_detail["candidates"]),
                "skipped_by_reason": _aggregate_skip_reasons(redistribute_detail["skipped"]),
            },
        }

        # Run ID: stable per-invocation. If the caller's JSON included
        # started_at, use its value as the anchor; else use now. Falling back
        # to now is safe (each run record is appended once).
        started_at = llm_reported.get("started_at") or now
        agent_from_env = os.environ.get("MIND_AGENT", "") or "unknown"
        run_id = "maint-" + started_at.replace(":", "").replace("-", "") + "-" + agent_from_env

        record = {
            "run_id": run_id,
            "agent": agent_from_env,
            "mode": llm_reported.get("mode", "standard"),
            "started_at": started_at,
            "ended_at": now,
            "candidates_pre_filter": pre_filter,
            "llm_reported": {
                k: v for k, v in llm_reported.items()
                if k not in ("mode", "started_at")
            },
            "post_run_debt": result["post_run_debt"],
        }

        log_path = str(WORLD_DIR / "tree-maintenance-log.jsonl")
        locked_append_jsonl(log_path, record)

        result["run_record"] = {
            "run_id": run_id,
            "log_path": log_path,
            "appended": True,
        }

    print(json.dumps(result, indent=2, ensure_ascii=False))


def cmd_set(args):
    # CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    # That pattern reads OUTSIDE the write lock, so two concurrent processes
    # both see the same baseline and the second writer clobbers the first.
    # Confidence updates are particularly nasty under that race because
    # _propagate_in_memory walks the parent chain in memory; a clobbered
    # write loses the propagation upward. locked_modify_yaml holds the
    # lock across read, modify, propagate, AND write — atomically. See
    # _fileops.py for the helper.
    if len(args.set) != 3:
        print("--set requires exactly 3 args: <key> <field> <value>", file=sys.stderr)
        sys.exit(1)
    key, field, value_str = args.set
    value = parse_value(value_str)

    from _fileops import locked_modify_yaml

    captured = {"node": None, "ancestors_updated": [], "capability_changes": []}

    def _do_set(data):
        if not isinstance(data, dict) or "nodes" not in data:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = data["nodes"]
        if key not in nodes:
            print("Node not found: " + key, file=sys.stderr)
            sys.exit(1)
        node = nodes[key]
        v = value
        if field == "file" and isinstance(v, str):
            v = normalize_virtual_path(v)
        node[field] = v
        # : stamp the dedicated PROGRESSION calibration signal (NOT
        # last_updated, per ) so an own-cloud reconcile preserves a
        # data-derived downgrade instead of reverting it via never-regress.
        if field in _PROGRESSION_STAMP_FIELDS:
            _stamp_progression(node)
        # : same for the CALIBRATION stamp (separate key, see above).
        if field in _CALIBRATION_STAMP_FIELDS:
            _stamp_calibration(node)
        # : BASE-class fields get a PER-FIELD amendment stamp, which is
        # what makes a BASE edit survive an own-cloud reconcile at all. Without
        # it the edit rides the date-granular last_updated LWW, ties on any
        # same-day peer copy, and loses the lexicographic content tiebreak
        # deterministically forever. No-ops for non-BASE fields.
        _stamp_amendment(node, field)
        #  (Option B): do NOT auto-bump per-node last_updated on a
        # metadata --set. node .md front matter is the single source of truth
        # (); the _tree.yaml index last_updated is synced to it ONLY by
        # tree-front-matter-sync.py (the Edit/Write PostToolUse hook, which
        # writes BOTH stores) and at node creation. The old auto-bump fired on
        # ANY non-date field (confidence/growth_state/summary), marching the
        # index AHEAD of the .md fm -> the index-ahead drift class (250 nodes;
        #  audit). Rationale: performance/agent-performance/
        # tree-maintenance-patterns.md "last_updated Index/Front-Matter Drift".
        # Explicit `--set <k> last_updated <d>` still lands via node[field]=v
        # above; the index-level data["last_updated"] below (tree-file write
        # time) is a DIFFERENT field and is intentionally retained.
        nodes[key] = node

        if field == "confidence":
            competence = _load_competence_config()
            ancestors_updated, capability_changes = _propagate_in_memory(
                nodes, key, competence)
            captured["ancestors_updated"] = ancestors_updated
            captured["capability_changes"] = capability_changes

        captured["node"] = dict(node)
        data["nodes"] = nodes
        data["last_updated"] = date.today().isoformat()
        return data

    locked_modify_yaml(_tree_path(), _do_set)

    # : post-lock body-presence advisory — enriching a bodiless node
    # is the desync signature (registered, enriched, retrieved, no content).
    warn_if_body_absent(key, (captured["node"] or {}).get("file"), "set")

    out = apply_defaults(captured["node"])
    out["key"] = key
    if field == "confidence":
        out["ancestors_updated"] = captured["ancestors_updated"]
        out["capability_changes"] = captured["capability_changes"]
    print(json.dumps(out, indent=2, ensure_ascii=False))


def _read_in_flight_goal_id():
    """Resolve the goal the CALLING SESSION is executing, for the ambient
    origin_goal_id stamp (g-325-06, Gate D spillover provenance; per-session since
    g-306-544). Fail-open: any error — no bound agent, missing file, parse error,
    no goal for this session — returns None, which means "stamp nothing".

    The agent-keyed in_flight row names the REDUCER's goal, so it answers only when
    the caller IS the reducer; a worker Body's own goal lives in its
    in_flight_bodies.<sid> row. _executing_goal.py holds the rule and MIND_SID names
    the caller. store_registry.py _rb_inject_source_goal (g-378-18813) and
    tree-front-matter-sync.py _read_in_flight_goal make the same call."""
    try:
        from _fileops import _agent_name
        agent_name = _agent_name()
        if not agent_name or WORLD_DIR is None:
            return None
        from _executing_goal import read_reducer_sid, resolve_executing_goal_id
        from _paths import AGENT_DIR, SESSION_DIRNAME
        state_dir = (AGENT_DIR / SESSION_DIRNAME) if AGENT_DIR else None
        return resolve_executing_goal_id(
            WORLD_DIR, agent_name, os.environ.get("MIND_SID", ""),
            read_reducer_sid(state_dir), core_path=WORLD_DIR / "team-state.yaml")
    except Exception:
        return None


def cmd_add_child(args):
    # CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    # The dedup gate (_enforce_dedup) and child-limit gate are TOCTOU-vulnerable
    # without holding the lock across read+write: process A reads "no
    # duplicate sibling", process B adds an identically-named child, process
    # A writes its add — duplicate keys collide and one of the two children
    # is silently overwritten in the YAML map. Same atomicity reason for
    # the parent-existence and unique-key validations. See locked_modify_yaml in _fileops.py.
    parent_key = args.add_child

    if sys.stdin.isatty():
        print("Error: expected JSON on stdin (not a terminal)", file=sys.stderr)
        sys.exit(1)
    raw = sys.stdin.read().strip()
    if not raw:
        print("No input provided on stdin", file=sys.stderr)
        sys.exit(1)
    try:
        child_data = json.loads(raw)
    except json.JSONDecodeError as e:
        print("Invalid JSON: " + str(e), file=sys.stderr)
        sys.exit(1)

    if "key" not in child_data:
        print("Child JSON must include 'key' field", file=sys.stderr)
        sys.exit(1)

    # rb-8572 (2026-08-20): a payload carrying body-bearing keys means the
    # caller believes add-child writes the .md body. It never has — the keys
    # were silently dropped, producing index-only orphan nodes whose file:
    # path 404s (two live instances found by the fleet sweep the same day).
    # Refusing ONLY on these keys cannot break the 8+ legitimate
    # register-before-author callers (none pass them — grepped 2026-08-21):
    # the register-then-author flow sends index fields only.
    _body_keys = [k for k in ("content", "body", "markdown") if k in child_data]
    if _body_keys:
        print(
            "Refusing --add-child: payload carries body-bearing key(s) "
            + ", ".join(repr(k) for k in _body_keys)
            + " but add-child registers the INDEX ONLY — the content would be "
            "silently dropped (rb-8572 orphan-node class). Write the .md body "
            "first (front matter + content) at the file: path, then register; "
            "or use the /tree add flow, which does both.",
            file=sys.stderr,
        )
        sys.exit(1)

    child_key = child_data["key"]

    from _fileops import locked_modify_yaml

    captured = {"child_node": None}

    def _do_add(tree):
        if not isinstance(tree, dict) or "nodes" not in tree:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = tree["nodes"]

        if parent_key not in nodes:
            print("Parent node not found: " + parent_key, file=sys.stderr)
            sys.exit(1)
        if child_key in nodes:
            print("Node key already exists: " + child_key, file=sys.stderr)
            sys.exit(1)

        # Pre-create duplicate gate (Phase 2 of cognitive-core curation plan).
        # Exits 2 on exact-key sibling, 3 on summary overlap. Bypass with --no-dedup.
        _enforce_dedup(parent_key, child_key, child_data.get("summary", ""),
                       tree, no_dedup=getattr(args, "no_dedup", False),
                       context="add-child")

        parent = nodes[parent_key]
        parent_depth = parent.get("depth", 0)

        # Capability-aware child limit (Phase 3 of cognitive-core curation plan).
        # Default mode `warn` logs but allows; `block` in config hard-enforces.
        _enforce_child_limit(parent_key, parent,
                             no_limit=getattr(args, "no_dedup", False),
                             accept_overflow=getattr(args, "accept_overflow", None),
                             context="add-child")

        child_node = {}
        if "file" not in child_data:
            child_node["file"] = compute_child_path(parent.get("file", ""), child_key)
        else:
            child_node["file"] = normalize_virtual_path(child_data["file"])
        child_node["depth"] = parent_depth + 1
        child_node["parent"] = parent_key
        child_node["children"] = child_data.get("children", [])
        child_node["child_count"] = len(child_node["children"])
        # : node_type is derive-always from child-presence (mirror
        # child_count) — set HERE at the create path, not copied (removed from
        # the allowlist below) and not via apply_defaults' fill-if-absent (which
        # also normalizes reads, masking on-disk drift). The parent-flip below
        # keeps a later-childed node correct; this keeps it correct AT creation.
        # Sibling .
        child_node["node_type"] = "interior" if child_node["children"] else "leaf"
        # poignancy (, BRD Gap 1a producer): copy an LLM-rated 1-10
        # importance value at creation so the tree-node write path assigns
        # poignancy AT WRITE TIME (the  blend consumes it). Absent →
        # apply_defaults sets None (null-safe). Without this allowlist entry a
        # poignancy in child_data would be silently dropped.
        # node_type intentionally excluded — derive-always at create ().
        for field in ("summary", "domain_confidence", "capability_level", "confidence",
                      "article_count", "growth_state", "origin_goal_id",
                      "poignancy"):
            if field in child_data:
                child_node[field] = child_data[field]
        # Inherit capability_level from parent when caller didn't specify one,
        # matching _enforce_child_limit's parent-defaulting convention.
        # apply_defaults will fall back to "EXPLORE" only if parent is also
        # missing capability_level (legacy data — backfill handles those).
        if "capability_level" not in child_node:
            parent_cl = parent.get("capability_level")
            if parent_cl:
                child_node["capability_level"] = parent_cl
        child_node = apply_defaults(child_node)
        # Stamp creation date so freshness/recency scoring has a real signal
        # on day 1 rather than waiting for the first content edit to backfill it.
        # : a node whose file is already on disk takes ITS front-matter
        # date, not today's (see registered_node_last_updated).
        child_node["last_updated"] = registered_node_last_updated(child_node["file"])
        # origin_goal_id (): record the EXECUTING goal that created this
        # node, for the Gate D SPILL-1 spillover analysis. Caller-wins (an explicit
        # value copied above is preserved); otherwise auto-inject from team-state
        # in_flight. Absent when no goal is executing (a manual add) — pre-
        # readers ignore the unknown field, so existing consumers parse unchanged.
        if "origin_goal_id" not in child_node:
            _origin = _read_in_flight_goal_id()
            if _origin:
                child_node["origin_goal_id"] = _origin

        nodes[child_key] = child_node
        if child_key not in parent.get("children", []):
            if "children" not in parent:
                parent["children"] = []
            parent["children"].append(child_key)
            parent["child_count"] = len(parent["children"])
            # : a freshly-created parent that gains its first
            # child via add-child must flip leaf->interior. add-child
            # updates child_count but historically left node_type stale,
            # mislabeling interior nodes as leaves (misleads retrieval/
            # decompose and trips tree-validate). Mirrors the cmd_reparent
            # new-parent idiom.
            if parent.get("node_type") == "leaf":
                parent["node_type"] = "interior"
        nodes[parent_key] = parent

        captured["child_node"] = dict(child_node)
        tree["nodes"] = nodes
        tree["last_updated"] = date.today().isoformat()
        return tree

    locked_modify_yaml(_tree_path(), _do_add)

    # : post-lock body-presence advisory. Silent on the canonical
    # body-first /tree add flow; fires when a registration lands with no body.
    # rb-8572: the fired flag also lands in the stdout JSON below — the stderr
    # line alone was swallowed by every `| tail` / stdout-capture invocation
    # shape, which is exactly how both live orphans got past it.
    _body_absent = warn_if_body_absent(
        child_key, (captured["child_node"] or {}).get("file"), "add-child")

    # S9: log the L1 pick for this add-child (fail-open).
    _log_l1_pick_for_key(
        child_key,
        decision_type="add-child",
        source=getattr(args, "encoding_source", None),
        reason=getattr(args, "encoding_reason", None),
    )

    out = apply_defaults(captured["child_node"])
    out["key"] = child_key
    if _body_absent:
        out["body_absent"] = True
        out["body_absent_hint"] = (
            "index registered but no .md exists at file: yet — author it now "
            "(rb-8572 / g-115-4140)"
        )
    print(json.dumps(out, indent=2, ensure_ascii=False))


def _check_subtree_orphan(nodes, child_key):
    """Return child_key's IMMEDIATE children list (one hop), or [] if absent
    or leaf. Used by cmd_remove_child + cmd_batch's remove-child as a refusal
    gate — if this returns non-empty, removing child_key would orphan its
    whole subtree (each descendant's `parent` field still points at the
    deleted key, leaving them unreachable from root, invisible to retrieval,
    and flagged as orphans by validate_tree). Immediate-children is a
    sufficient gate: if there are no children, there are no descendants,
    and removal is safe.
    """
    if child_key not in nodes:
        return []
    return list(nodes[child_key].get("children") or [])


def cmd_remove_child(args):
    # CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    # The orphan gate (_check_subtree_orphan) is TOCTOU-vulnerable without
    # holding the lock across read+write: process A reads "no children"
    # → passes the gate, while process B adds a child concurrently
    # → process A writes the removal, leaving B's new child orphaned.
    # locked_modify_yaml holds the lock across read, gate-check, AND
    # write so the gate decision and the removal are atomic. See
    # _fileops.py for the helper.
    if len(args.remove_child) != 2:
        print("--remove-child requires exactly 2 args: <parent-key> <child-key>", file=sys.stderr)
        sys.exit(1)
    parent_key, child_key = args.remove_child

    from _fileops import locked_modify_yaml

    def _do_remove(data):
        if not isinstance(data, dict) or "nodes" not in data:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = data["nodes"]
        if parent_key not in nodes:
            print("Parent node not found: " + parent_key, file=sys.stderr)
            sys.exit(1)
        parent = nodes[parent_key]
        children = parent.get("children", [])
        if child_key not in children:
            print("Child '{}' not in parent '{}' children list".format(child_key, parent_key), file=sys.stderr)
            sys.exit(1)

        descendants = _check_subtree_orphan(nodes, child_key)
        if descendants:
            print(
                "Refused: '{}' has {} descendant(s) ({}). Remove them first "
                "(depth-first) — removing this node now would orphan the "
                "subtree.".format(child_key, len(descendants), ", ".join(descendants)),
                file=sys.stderr,
            )
            sys.exit(2)

        children.remove(child_key)
        parent["children"] = children
        parent["child_count"] = len(children)
        if not children:
            # : removing the last child flips parent interior->leaf
            # (mirrors cmd_reparent old-parent path; symmetric to the
            #  add-child leaf->interior flip).
            parent["node_type"] = "leaf"
        nodes[parent_key] = parent
        if child_key in nodes:
            del nodes[child_key]
        data["nodes"] = nodes
        # tree_growth_log PRUNE row (). Standalone --remove-child
        # gets the SAME row a batch remove-child gets — otherwise the two
        # removal paths disagree, which is the split this goal exists to close.
        _growth_record_batch(
            data,
            [{"op": "remove-child", "key": parent_key, "child_key": child_key}],
            date.today().isoformat())
        data["last_updated"] = date.today().isoformat()
        return data

    locked_modify_yaml(_tree_path(), _do_remove)

    # : sweep dangling cross-refs in dependent stores (experience,
    # reasoning-bank, guardrails). Without this, deleting a tree node leaves
    # tree_nodes_related / experience_ref pointers that match no node and
    # the learning-routing ratchet drifts from baseline 0. Sweep runs after
    # the lock releases — repair script holds its own per-file locks via
    # tempfile+replace and is idempotent.
    _post_remove_sweep_dangling([child_key])

    print(json.dumps({"removed": child_key, "parent": parent_key}, ensure_ascii=False))


def _post_remove_sweep_dangling(removed_slugs):
    """Null dangling cross-refs in learning stores after tree node removal.

    Invoked by cmd_remove_child and cmd_batch ("remove-child" op) AFTER the
    tree write completes. Delegates to learning-routing-repair.py --apply,
    which (a) scans reasoning-bank, guardrails, and per-agent experience.jsonl
    for refs that no longer resolve, (b) nulls those fields, and (c) writes
    old values to world/.history/learning-routing-repair-YYYY-MM-DD.jsonl.

    Failures here do NOT roll back the tree mutation — the tree write is
    primary, the sweep is cleanup. Any leftover dangling refs surface on the
    next learning-routing-ratchet run, which the agent can resolve via the
    same repair script.

    See g-248-83 (closes the silent-drift class where tree-edit-driven node
    deletion leaked 105 dangling refs across 5 files).
    """
    if not removed_slugs:
        return
    repair_py = Path(__file__).resolve().parent / "learning-routing-repair.py"
    if not repair_py.exists():
        return
    import subprocess
    # : pass an EXPLICIT env naming THIS process's own world. The
    # child re-resolves _paths.WORLD_DIR from MIND_WORLD at its own import,
    # so without this it resolves the caller's ambient world whenever the
    # caller re-pointed the world for the parent's tree write (a test's tmp
    # fixture) — and --apply then NULLS refs in THAT world's live stores.
    # tree.py's WORLD_DIR is import-time-fixed, so mirroring it into the
    # child keeps the sweep hermetic against the tree write it cleans up.
    # MIND_META is forwarded only when set (same import-time resolution;
    # the child's own resolution is the default otherwise).
    sweep_env = dict(os.environ)
    if WORLD_DIR is not None:
        sweep_env["MIND_WORLD"] = str(WORLD_DIR)
    if META_DIR is not None:
        sweep_env["MIND_META"] = str(META_DIR)
    try:
        # sys.executable bypasses the Windows python3 → Microsoft-Store-stub
        # trap (CLAUDE.md "Python Invocation"). Capture output so the
        # cleanup's stdout doesn't pollute tree.py's JSON output.
        result = subprocess.run(
            [sys.executable, str(repair_py), "--apply"],
            capture_output=True, text=True, timeout=30, env=sweep_env,
        )
        # Repair exit codes: 0 = clean OR applied. Anything else is a real
        # error worth surfacing; --apply never returns 1 (that's dry-run only).
        if result.returncode != 0:
            # Lead with the repair's REFUSED line: stderr opens with unrelated
            # backend notes, so a bare head slice cut the reason off ().
            # Otherwise print the TAIL, where a crash puts its exception
            # ().
            stderr = (result.stderr or "").strip()
            refused = [ln for ln in stderr.splitlines() if "REFUSED" in ln]
            print(
                "[tree.py] post-remove sweep failed (exit {}): {}".format(
                    result.returncode,
                    " | ".join(refused) if refused else stderr[-200:]),
                file=sys.stderr,
            )
    except (subprocess.SubprocessError, FileNotFoundError, OSError) as exc:
        print("[tree.py] post-remove sweep error: {}".format(exc), file=sys.stderr)


def cmd_increment(args):
    # CRITICAL — DO NOT revert to the older read_tree()+write_tree() pattern.
    # That pattern read the tree OUTSIDE the write lock, which let two
    # concurrent processes both observe counter=N and both write N+1,
    # silently dropping one increment. journal-append.sh's tree-cite scan
    # and retrieve.py's locked retrieval-count bumps all hit this path
    # under multi-agent contention. locked_modify_yaml holds the lock
    # across read AND write, closing the race. See _fileops.py.
    if len(args.increment) != 2:
        print("--increment requires exactly 2 args: <key> <field>", file=sys.stderr)
        sys.exit(1)
    key, field = args.increment

    from _fileops import locked_modify_yaml

    captured = {"node": None}

    def _bump(data):
        if not isinstance(data, dict) or "nodes" not in data:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = data["nodes"]
        if key not in nodes:
            print("Node not found: " + key, file=sys.stderr)
            sys.exit(1)
        node = nodes[key]
        current = node.get(field, 0)
        if not isinstance(current, (int, float)):
            current = 0
        node[field] = current + 1
        if field in _UTILITY_RATIO_FIELDS:
            _recompute_utility_ratio(node)
        nodes[key] = node
        data["last_updated"] = date.today().isoformat()
        captured["node"] = dict(node)
        return data

    locked_modify_yaml(_tree_path(), _bump)

    out = apply_defaults(captured["node"])
    out["key"] = key
    print(json.dumps(out, indent=2, ensure_ascii=False))


def cmd_batch(args):
    """Batch update: read JSON operations from stdin and apply atomically.

    Supports 5 op types: set, increment, add-child, remove-child, propagate.
    All mutations happen in a single read-write cycle. Propagate ops run LAST
    so they see updated children from earlier ops in the same batch.

    CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    All validation, mutation, and propagation happen INSIDE locked_modify_yaml's
    lock. The orphan gate on remove-child is TOCTOU-vulnerable without that
    lock (process A reads "no children" → passes gate → process B adds a
    child → process A writes the removal → orphaned). Same atomicity reason
    applies to add-child's dedup gate, the forward-reference validation,
    and the propagate-walks-children phase. See _fileops.py.
    """
    if sys.stdin.isatty():
        print("Error: expected JSON on stdin (not a terminal)", file=sys.stderr)
        sys.exit(1)
    raw = sys.stdin.read().strip()
    if not raw:
        print("No input provided on stdin", file=sys.stderr)
        sys.exit(1)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        print("Invalid JSON: " + str(e), file=sys.stderr)
        sys.exit(1)

    operations = data.get("operations", [])
    if not operations:
        print("No operations in batch", file=sys.stderr)
        sys.exit(1)

    valid_ops = ("set", "increment", "add-child", "remove-child", "propagate")

    # Collect child keys that add-child ops will create (for forward-reference
    # validation). Doing this OUTSIDE the lock is safe — it's a pure function
    # of the input operations, not the tree state.
    pending_child_keys = set()
    for op in operations:
        if op.get("op") == "add-child":
            child = op.get("child", {})
            if child.get("key"):
                pending_child_keys.add(child["key"])

    from _fileops import locked_modify_yaml

    captured = {"updated_nodes": [], "propagate_results": []}
    removed_slugs = []  # : collect for post-lock cleanup sweep
    added_child_keys = []  # S9: collect for post-lock L1-pick logging
    batch_set_keys = []  # : collect for post-lock body-presence advisory

    def _do_batch(tree):
        if not isinstance(tree, dict) or "nodes" not in tree:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = tree["nodes"]

        # Split into mutation ops and propagate ops (validation phase inside
        # the lock — forward-reference checks against `nodes` need the
        # locked-read snapshot).
        mutation_ops = []
        propagate_ops = []
        for i, op in enumerate(operations):
            op_type = op.get("op")
            key = op.get("key")
            if not op_type or not key:
                print("Operation {} missing required fields (op, key)".format(i), file=sys.stderr)
                sys.exit(1)
            if op_type not in valid_ops:
                print("Operation {} has invalid op '{}' (must be one of: {})".format(
                    i, op_type, ", ".join(valid_ops)), file=sys.stderr)
                sys.exit(1)
            # Key existence check: skip for add-child (creates new nodes) and for keys
            # that will be created by add-child ops earlier in this batch.
            if op_type != "add-child" and key not in nodes and key not in pending_child_keys:
                print("Operation {} references non-existent node '{}'".format(i, key), file=sys.stderr)
                sys.exit(1)
            # set/increment require field
            if op_type in ("set", "increment") and not op.get("field"):
                print("Operation {} ({}) missing required 'field'".format(i, op_type), file=sys.stderr)
                sys.exit(1)
            # add-child requires child dict with key
            if op_type == "add-child":
                child = op.get("child", {})
                if not child.get("key"):
                    print("Operation {} (add-child) missing child.key".format(i), file=sys.stderr)
                    sys.exit(1)
                if key not in nodes:
                    print("Operation {} (add-child) parent '{}' not found".format(i, key), file=sys.stderr)
                    sys.exit(1)
            # remove-child requires child_key
            if op_type == "remove-child" and not op.get("child_key"):
                print("Operation {} (remove-child) missing 'child_key'".format(i), file=sys.stderr)
                sys.exit(1)

            if op_type == "propagate":
                propagate_ops.append(op)
            else:
                mutation_ops.append(op)

        # Phase 1: Apply mutation ops sequentially
        updated_keys = set()
        for op in mutation_ops:
            op_type = op["op"]
            key = op["key"]

            if op_type == "set":
                node = nodes[key]
                field = op["field"]
                value = op.get("value")
                if isinstance(value, str):
                    value = parse_value(value)
                if field == "file" and isinstance(value, str):
                    value = normalize_virtual_path(value)
                node[field] = value
                if field in _PROGRESSION_STAMP_FIELDS:
                    _stamp_progression(node)  #  (see cmd_set)
                if field in _CALIBRATION_STAMP_FIELDS:
                    _stamp_calibration(node)  #  (see cmd_set)
                _stamp_amendment(node, field)  #  (see cmd_set)
                #  (Option B): no per-node last_updated auto-bump on
                # batch --set, same as cmd_set above. node .md fm is the single
                # source of truth (); the index last_updated is synced
                # ONLY by tree-front-matter-sync.py + at node creation. Old
                # auto-bump caused index-ahead drift on metadata-field sets.
                nodes[key] = node
                updated_keys.add(key)
                batch_set_keys.append(key)  # 

            elif op_type == "increment":
                node = nodes[key]
                field = op["field"]
                current = node.get(field, 0)
                if not isinstance(current, (int, float)):
                    current = 0
                node[field] = current + 1
                if field in _UTILITY_RATIO_FIELDS:
                    _recompute_utility_ratio(node)
                nodes[key] = node
                updated_keys.add(key)

            elif op_type == "add-child":
                parent_key = key
                child_data = op["child"]
                child_key = child_data["key"]
                if child_key in nodes:
                    print("Batch add-child: node key already exists: " + child_key, file=sys.stderr)
                    sys.exit(1)
                # Pre-create dedup gate (same as single-op add-child).
                _enforce_dedup(parent_key, child_key, child_data.get("summary", ""),
                               tree, no_dedup=getattr(args, "no_dedup", False),
                               context="batch add-child")
                parent = nodes[parent_key]
                parent_depth = parent.get("depth", 0)
                _enforce_child_limit(parent_key, parent,
                                     no_limit=getattr(args, "no_dedup", False),
                                     accept_overflow=getattr(args, "accept_overflow", None),
                                     context="batch add-child")
                child_node = {}
                if "file" not in child_data:
                    child_node["file"] = compute_child_path(parent.get("file", ""), child_key)
                else:
                    child_node["file"] = normalize_virtual_path(child_data["file"])
                child_node["depth"] = parent_depth + 1
                child_node["parent"] = parent_key
                child_node["children"] = child_data.get("children", [])
                child_node["child_count"] = len(child_node["children"])
                # : node_type is derive-always from child-presence
                # (mirror child_count) — set at the create path, not copied
                # (removed from the allowlist below) and not via apply_defaults'
                # fill-if-absent. Mirrors cmd_add_child. Sibling .
                child_node["node_type"] = "interior" if child_node["children"] else "leaf"
                # poignancy () + origin_goal_id ( / ):
                # batch add-child mirrors cmd_add_child — copy the LLM-rated 1-10
                # poignancy AND the executing-goal provenance at creation. The
                # origin_goal_id allowlist entry landed only in cmd_add_child, so
                # every batch-created node was invisible to the Gate D SPILL-1
                # attribution (duplicated-path divergence, rb-1776). Restored here.
                # node_type intentionally excluded — derive-always at create ().
                for field in ("summary", "domain_confidence", "capability_level", "confidence",
                              "article_count", "growth_state", "origin_goal_id",
                              "poignancy"):
                    if field in child_data:
                        child_node[field] = child_data[field]
                if "capability_level" not in child_node:
                    parent_cl = parent.get("capability_level")
                    if parent_cl:
                        child_node["capability_level"] = parent_cl
                child_node = apply_defaults(child_node)
                # : mirror cmd_add_child — a node whose file is already
                # on disk takes ITS front-matter date, not today's.
                child_node["last_updated"] = registered_node_last_updated(child_node["file"])
                # origin_goal_id auto-inject ( / ): mirror
                # cmd_add_child — caller-wins (an explicit value copied above is
                # preserved); otherwise auto-inject from team-state in_flight.
                if "origin_goal_id" not in child_node:
                    _origin = _read_in_flight_goal_id()
                    if _origin:
                        child_node["origin_goal_id"] = _origin
                nodes[child_key] = child_node
                if child_key not in parent.get("children", []):
                    if "children" not in parent:
                        parent["children"] = []
                    parent["children"].append(child_key)
                    parent["child_count"] = len(parent["children"])
                    # : flip parent leaf->interior on first child
                    # (mirrors cmd_add_child / cmd_reparent new-parent idiom).
                    if parent.get("node_type") == "leaf":
                        parent["node_type"] = "interior"
                nodes[parent_key] = parent
                updated_keys.add(child_key)
                updated_keys.add(parent_key)
                added_child_keys.append(child_key)

            elif op_type == "remove-child":
                parent_key = key
                child_key = op["child_key"]
                # Same subtree-orphan gate as cmd_remove_child. Refuse in-batch
                # rather than partially apply — write_tree is single-shot so a
                # refused remove leaves the entire batch unwritten (caller can
                # fix and retry, or list the descendants earlier in the same
                # batch so they're gone by the time this op runs).
                descendants = _check_subtree_orphan(nodes, child_key)
                if descendants:
                    print(
                        "Refused remove-child in batch (parent={}, child={}): "
                        "child still has {} descendant(s) ({}). Remove them "
                        "first (depth-first).".format(
                            parent_key, child_key,
                            len(descendants), ", ".join(descendants)),
                        file=sys.stderr,
                    )
                    sys.exit(2)
                parent = nodes[parent_key]
                children = parent.get("children", [])
                if child_key in children:
                    children.remove(child_key)
                    parent["children"] = children
                    parent["child_count"] = len(children)
                    if not children:
                        # : last-child removal flips parent
                        # interior->leaf (mirrors cmd_reparent; symmetric to
                        # the  add-child path).
                        parent["node_type"] = "leaf"
                if child_key in nodes:
                    del nodes[child_key]
                    removed_slugs.append(child_key)  # : track for sweep
                nodes[parent_key] = parent
                updated_keys.add(parent_key)

        # Phase 2: Apply propagate ops LAST (sees all mutations from Phase 1)
        propagate_results = []
        if propagate_ops:
            competence = _load_competence_config()
            for op in propagate_ops:
                p_key = op["key"]
                ancestors_updated, capability_changes = _propagate_in_memory(nodes, p_key, competence)
                propagate_results.append({
                    "source_node": p_key,
                    "ancestors_updated": ancestors_updated,
                    "capability_changes": capability_changes,
                })
                for anc in ancestors_updated:
                    updated_keys.add(anc["key"])

        # Capture output snapshot INSIDE the lock — once we release, another
        # writer could change `nodes` and the printed JSON would lie about
        # the post-batch state.
        for key in updated_keys:
            if key in nodes:
                out = apply_defaults(nodes[key])
                out["key"] = key
                captured["updated_nodes"].append(out)
        captured["propagate_results"] = propagate_results

        tree["nodes"] = nodes
        # tree_growth_log: DECOMPOSE + PRUNE rows for this batch ().
        # SSOT in _growth_log.py — the daemon's batch branch calls the SAME
        # function, which is what stops this log going silent on one write path
        # while working on the other (the  shape). Must run INSIDE
        # the lock and BEFORE serialization: it mutates `tree`. Fail-open.
        _growth_record_batch(tree, mutation_ops, date.today().isoformat())
        tree["last_updated"] = date.today().isoformat()
        return tree

    locked_modify_yaml(_tree_path(), _do_batch)

    # : post-lock body-presence advisory for nodes this batch
    # REGISTERED (add-child) or ENRICHED (set). Deliberately excludes parents
    # touched only by child-list bookkeeping and propagate-walked ancestors —
    # the advisory targets the registration/enrichment surface, not reads.
    # A key set-then-removed in the same batch is absent from updated_nodes
    # and correctly skipped.
    _warn_keys = set(added_child_keys) | set(batch_set_keys)
    if _warn_keys:
        for _n in captured["updated_nodes"]:
            if _n.get("key") in _warn_keys:
                warn_if_body_absent(_n["key"], _n.get("file"), "batch")

    # : post-lock sweep for any remove-child ops in this batch.
    _post_remove_sweep_dangling(removed_slugs)

    # S9: per-op L1 pick logging for each add-child in this batch (fail-open).
    source = getattr(args, "encoding_source", None)
    reason = getattr(args, "encoding_reason", None)
    for ck in added_child_keys:
        _log_l1_pick_for_key(ck, decision_type="batch-add-child",
                              source=source, reason=reason)

    # Backward compat: plain array if no propagate ops
    if not captured["propagate_results"]:
        print(json.dumps(captured["updated_nodes"], indent=2, ensure_ascii=False))
    else:
        print(json.dumps({
            "updated_nodes": captured["updated_nodes"],
            "propagate": captured["propagate_results"],
        }, indent=2, ensure_ascii=False))


def _load_competence_config():
    """Load competence mapping from config, with defaults."""
    config_path = str(CONFIG_DIR / "tree.yaml")
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
        return config.get("domain_health", {}).get("competence_mapping", {})
    return {"EXPLORE": 0.25, "CALIBRATE": 0.50, "EXPLOIT": 0.75, "MASTER": 1.00}


def _graduate_node_level(node, competence):
    """Recompute a single node's capability_level from its own confidence
    against the competence_mapping thresholds. Mutates node in place when
    the level changes.

    Returns (old_level, new_level) if changed, else (None, None). Nodes
    without numeric confidence are skipped — structural/placeholder nodes
    keep whatever capability_level they had.
    """
    conf = node.get("confidence")
    if conf is None or not isinstance(conf, (int, float)):
        return None, None
    levels_sorted = sorted(competence.items(), key=lambda x: x[1])
    if not levels_sorted:
        return None, None
    old_level = node.get("capability_level", "") or ""
    new_level = "EXPLORE"
    for level_name, threshold in levels_sorted:
        if conf >= threshold:
            new_level = level_name
    if old_level != new_level:
        node["capability_level"] = new_level
        return old_level, new_level
    return None, None


def _propagate_in_memory(nodes, key, competence):
    """Propagate confidence up parent chain. Mutates nodes in place.
    Returns (ancestors_updated, capability_changes).

    Also re-evaluates the source node's OWN capability_level from its
    current confidence (self-graduation) — without this step, leaf writes
    leave the source's capability_level stale. See rb-228, g-115-37.

    Walks ancestors from key to root. For each ancestor, computes avg
    confidence from its children, updates confidence + domain_confidence,
    and detects capability_level threshold crossings.
    """
    levels_sorted = sorted(competence.items(), key=lambda x: x[1])

    # Walk ancestors using nodes dict directly (no tree wrapper needed)
    if key not in nodes:
        return [], []

    ancestors_updated = []
    capability_changes = []

    # Self-graduation: the ancestor loop below skips the source node
    # (result_chain[1:]), so without this step a leaf whose confidence was
    # just raised above a threshold keeps its old capability_level forever.
    src_old, src_new = _graduate_node_level(nodes[key], competence)
    if src_old is not None:
        capability_changes.append({
            "key": key,
            "old_level": src_old,
            "new_level": src_new,
        })

    result_chain = []
    visited = set()
    current = key
    while current is not None:
        if current in visited or current not in nodes:
            break
        visited.add(current)
        result_chain.append(current)
        current = nodes[current].get("parent")

    if len(result_chain) < 2:
        return ancestors_updated, capability_changes

    for anc_key in result_chain[1:]:  # skip self (index 0) — handled above
        anc_node = nodes.get(anc_key)
        if not anc_node:
            break

        children_keys = anc_node.get("children", [])
        if not children_keys:
            continue

        child_confidences = []
        for ck in children_keys:
            if ck in nodes:
                c = nodes[ck].get("confidence")
                if c is not None and isinstance(c, (int, float)):
                    child_confidences.append(c)

        if not child_confidences:
            continue

        new_confidence = round(sum(child_confidences) / len(child_confidences), 4)
        old_confidence = anc_node.get("confidence")
        if old_confidence is not None:
            old_confidence = round(float(old_confidence), 4)

        old_level = anc_node.get("capability_level", "EXPLORE")
        new_level = "EXPLORE"
        for level_name, threshold in levels_sorted:
            if new_confidence >= threshold:
                new_level = level_name

        capability_changed = old_level != new_level

        anc_node["confidence"] = new_confidence
        anc_node["domain_confidence"] = new_confidence
        if capability_changed:
            anc_node["capability_level"] = new_level
        nodes[anc_key] = anc_node

        ancestors_updated.append({
            "key": anc_key,
            "old_confidence": old_confidence,
            "new_confidence": new_confidence,
            "capability_changed": capability_changed,
        })

        if capability_changed:
            capability_changes.append({
                "key": anc_key,
                "old_level": old_level,
                "new_level": new_level,
            })

        if old_confidence is not None and old_confidence == new_confidence:
            break

    return ancestors_updated, capability_changes


def cmd_propagate(args):
    """Propagate confidence up parent chain from a node.

    CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    Propagation walks ancestor children to compute averages; running the
    walk OUTSIDE the lock means a concurrent cmd_set on a sibling can
    invalidate the average between read and write. locked_modify_yaml
    holds the lock across the whole walk. See _fileops.py.
    """
    key = args.propagate

    from _fileops import locked_modify_yaml

    captured = {"ancestors_updated": [], "capability_changes": []}

    def _do_propagate(tree):
        if not isinstance(tree, dict) or "nodes" not in tree:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = tree["nodes"]
        competence = _load_competence_config()
        ancestors_updated, capability_changes = _propagate_in_memory(nodes, key, competence)
        captured["ancestors_updated"] = ancestors_updated
        captured["capability_changes"] = capability_changes
        tree["nodes"] = nodes
        tree["last_updated"] = date.today().isoformat()
        return tree

    locked_modify_yaml(_tree_path(), _do_propagate)

    result = {
        "source_node": key,
        "ancestors_updated": captured["ancestors_updated"],
        "capability_changes": captured["capability_changes"],
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))


def cmd_reconcile_capabilities(args):
    """Batch reconciliation: recompute capability_level for every node from
    its confidence against the competence_mapping thresholds. One-shot
    cleanup for historical debt — nodes whose capability_level was never
    re-evaluated after confidence writes (see rb-228, g-115-37). After the
    self-graduation fix in _propagate_in_memory, this should be idempotent
    and only show changes the first time it runs.

    CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    The whole-tree walk must run inside the lock; otherwise a concurrent
    cmd_set on a node's confidence can land BETWEEN this walk's read and
    write, and the walk's stale snapshot will overwrite the cmd_set value.
    See _fileops.py.
    """
    from _fileops import locked_modify_yaml

    captured = {"changes": [], "total_nodes": 0}

    def _do_reconcile(tree):
        if not isinstance(tree, dict) or "nodes" not in tree:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = tree["nodes"]
        competence = _load_competence_config()

        changes = []
        for key, node in nodes.items():
            old_level, new_level = _graduate_node_level(node, competence)
            if old_level is not None:
                changes.append({
                    "key": key,
                    "old_level": old_level,
                    "new_level": new_level,
                    "confidence": node.get("confidence"),
                })

        captured["changes"] = changes
        captured["total_nodes"] = len(nodes)
        tree["nodes"] = nodes
        tree["last_updated"] = date.today().isoformat()
        return tree

    locked_modify_yaml(_tree_path(), _do_reconcile)

    result = {
        "reconciled": len(captured["changes"]),
        "total_nodes": captured["total_nodes"],
        "changes": captured["changes"],
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))


def cmd_reparent(args):
    """Reparent a node: move it from its current parent to a new parent.

    Atomically updates _tree.yaml: removes from old parent, adds to new parent,
    recomputes file paths and depths for the entire subtree, propagates confidence
    to both old and new parent chains. Physical file moves are NOT performed —
    they are reported in the output for the LLM to execute.

    CRITICAL — DO NOT split this back into read_tree() ... write_tree(tree).
    Reparent has more invariants per write than any other tree mutation
    (circular check, depth check, dual-chain propagation, subtree
    file-path recomputation). Running these checks OUTSIDE the lock means
    any concurrent writer between the validation and the write can
    invalidate a check the validation thought it had nailed down.
    locked_modify_yaml holds the lock across the whole sequence. See
    _fileops.py.
    """
    node_key, new_parent_key = args.reparent

    from _fileops import locked_modify_yaml

    captured = {
        "file_moves": [], "old_parent_key": None, "new_depth": None,
        "old_ancestors": [], "old_cap": [], "new_ancestors": [], "new_cap": [],
    }

    def _do_reparent(tree):
        if not isinstance(tree, dict) or "nodes" not in tree:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = tree["nodes"]

        # --- Validation ---
        if node_key not in nodes:
            print("Node not found: " + node_key, file=sys.stderr)
            sys.exit(1)
        if new_parent_key not in nodes:
            print("New parent not found: " + new_parent_key, file=sys.stderr)
            sys.exit(1)
        if node_key == "root":
            print("Cannot reparent root node", file=sys.stderr)
            sys.exit(1)
        if node_key == new_parent_key:
            print("Cannot reparent a node to itself", file=sys.stderr)
            sys.exit(1)

        node = nodes[node_key]
        old_parent_key = node.get("parent")
        if old_parent_key is None:
            print("Node '{}' has no parent (is it root?)".format(node_key), file=sys.stderr)
            sys.exit(1)
        if old_parent_key not in nodes:
            print("Old parent '{}' not found in tree".format(old_parent_key), file=sys.stderr)
            sys.exit(1)
        if new_parent_key == old_parent_key:
            print("Node '{}' is already a child of '{}'".format(node_key, new_parent_key), file=sys.stderr)
            sys.exit(1)

        # Circular check: new parent must not be a descendant of node
        descendants = set()
        stack = [node_key]
        while stack:
            cur = stack.pop()
            for child in nodes.get(cur, {}).get("children", []):
                if child not in descendants:
                    descendants.add(child)
                    stack.append(child)
        if new_parent_key in descendants:
            print("Cannot reparent: '{}' is a descendant of '{}'".format(new_parent_key, node_key), file=sys.stderr)
            sys.exit(1)

        # Depth check
        d_max = _config_d_max()
        new_parent_depth = nodes[new_parent_key].get("depth", 0)

        def max_subtree_depth(key, nodes_dict):
            """Return the max depth offset below key (0 if leaf)."""
            children = nodes_dict.get(key, {}).get("children", [])
            if not children:
                return 0
            return 1 + max(max_subtree_depth(c, nodes_dict) for c in children)

        subtree_height = max_subtree_depth(node_key, nodes)
        new_max_depth = new_parent_depth + 1 + subtree_height
        if new_max_depth > d_max:
            print("Reparent would exceed D_max={}: deepest descendant would be at depth {}".format(
                d_max, new_max_depth), file=sys.stderr)
            sys.exit(1)

        # --- Execute reparent ---
        old_parent = nodes[old_parent_key]
        old_children = old_parent.get("children", [])
        if node_key in old_children:
            old_children.remove(node_key)
        old_parent["children"] = old_children
        old_parent["child_count"] = len(old_children)
        if not old_children:
            old_parent["node_type"] = "leaf"

        new_parent = nodes[new_parent_key]
        if "children" not in new_parent:
            new_parent["children"] = []
        new_parent["children"].append(node_key)
        new_parent["child_count"] = len(new_parent["children"])
        if new_parent.get("node_type") == "leaf":
            new_parent["node_type"] = "interior"

        node["parent"] = new_parent_key

        file_moves = []

        def recompute_subtree(key, parent_file, parent_depth):
            n = nodes[key]
            old_file = n.get("file", "")
            new_depth = parent_depth + 1
            new_file = compute_child_path(parent_file, key)
            if old_file != new_file:
                file_moves.append({"key": key, "old": old_file, "new": new_file})
            n["file"] = new_file
            n["depth"] = new_depth
            for child_key in n.get("children", []):
                recompute_subtree(child_key, new_file, new_depth)

        recompute_subtree(node_key, new_parent.get("file", ""), new_parent_depth)

        competence = _load_competence_config()
        new_ancestors, new_cap = _propagate_in_memory(nodes, node_key, competence)
        old_ancestors, old_cap = _propagate_in_memory(nodes, old_parent_key, competence)

        captured["file_moves"] = file_moves
        captured["old_parent_key"] = old_parent_key
        captured["new_depth"] = nodes[node_key].get("depth")
        captured["old_ancestors"] = old_ancestors
        captured["old_cap"] = old_cap
        captured["new_ancestors"] = new_ancestors
        captured["new_cap"] = new_cap

        tree["nodes"] = nodes
        # tree_growth_log REPARENT row () — inside the lock, before
        # serialization. Same SSOT as the batch path; daemon mirrors this.
        _growth_record_reparent(tree, node_key, new_parent_key,
                                date.today().isoformat())
        tree["last_updated"] = date.today().isoformat()
        return tree

    locked_modify_yaml(_tree_path(), _do_reparent)

    # S9: log the L1 pick for this reparent (fail-open). Crosses-L1
    # reparents are the highest-signal events in the log — they directly
    # change which L1 a subtree contributes to.
    _log_l1_pick_for_key(
        node_key,
        decision_type="reparent",
        source=getattr(args, "encoding_source", None),
        reason=getattr(args, "encoding_reason", None),
    )

    result = {
        "reparented": node_key,
        "old_parent": captured["old_parent_key"],
        "new_parent": new_parent_key,
        "new_depth": captured["new_depth"],
        "file_moves": captured["file_moves"],
        "old_chain_propagation": {
            "ancestors_updated": captured["old_ancestors"],
            "capability_changes": captured["old_cap"],
        },
        "new_chain_propagation": {
            "ancestors_updated": captured["new_ancestors"],
            "capability_changes": captured["new_cap"],
        },
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Memory tree engine for _tree.yaml")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # read
    p_read = subparsers.add_parser("read", help="Read tree data")
    read_group = p_read.add_mutually_exclusive_group(required=True)
    read_group.add_argument("--node", type=str, help="Full node JSON with defaults applied")
    read_group.add_argument("--path", type=str, help="File path string for a node")
    read_group.add_argument("--ancestors", type=str, help="Parent chain array (node -> root)")
    read_group.add_argument("--children", type=str, help="Immediate children as JSON array")
    read_group.add_argument("--leaves", action="store_true", help="All leaf nodes")
    read_group.add_argument("--leaves-under", type=str, help="Leaf descendants of a subtree")
    read_group.add_argument("--stats", action="store_true", help="Node counts by depth")
    read_group.add_argument("--child-path", nargs=2, metavar=("PARENT", "SLUG"),
                            help="Compute file path for new child")
    read_group.add_argument("--validate", action="store_true", help="Check parent-child consistency")
    read_group.add_argument("--decompose-candidates", action="store_true",
                            help="Leaf nodes exceeding decompose_threshold lines")
    read_group.add_argument("--redistribute-candidates", action="store_true",
                            help="Interior nodes with large bodies exceeding decompose_threshold lines")
    read_group.add_argument("--find", type=str,
                            help="Find best-matching node(s) for text query")
    read_group.add_argument("--active-content", type=str, metavar="KEYS",
                            help=("Return only ## Decision Rules and ## Verified Values "
                                  "sections from node .md. One key: one object. "
                                  "Comma-joined keys: a JSON list, one row per key; "
                                  "exit 1 after every row when any key was not read."))
    read_group.add_argument("--distill-candidates", action="store_true",
                            help="Leaf nodes eligible for DISTILL based on utility thresholds")
    read_group.add_argument("--shrink-candidates", action="store_true",
                            help=("MERGE / PRUNE / RETIRE / interior-REVIEW candidates "
                                  "for /tree maintain, body-read gate applied. "
                                  "Exit 2 on an unreadable tree or tree.yaml."))
    read_group.add_argument("--maintain-plan", action="store_true",
                            help=("Every /tree maintain op's candidates (the four "
                                  "scans, ready_to_split nodes, unmapped_categories) "
                                  "and the --mode caps in one JSON object. Exit 2 "
                                  "when any part could not be read."))
    read_group.add_argument("--debt", action="store_true",
                            help=("g-115-5421: the ACTIONABLE tree-debt number "
                                  "(decompose + distill excluding bare low_utility) "
                                  "vs tree_debt_check.debt_threshold and its *3 "
                                  "auto-backlog trigger. Single code-derived "
                                  "source for the prose predicate sites; never "
                                  "hand-sum candidate lists."))
    read_group.add_argument("--maintenance", action="store_true",
                            help="Top-level maintenance cadence block from _tree.yaml (single source of truth)")
    read_group.add_argument("--summary", action="store_true",
                            help="Compact tree overview: keys, summaries, depth, capability, confidence, children keys")
    p_read.add_argument("--threshold", type=int, default=None,
                        help="Line count threshold for --decompose-candidates / --redistribute-candidates (default: 80)")
    p_read.add_argument("--top", type=int, default=3,
                        help="Max results for --find (default: 3)")
    p_read.add_argument("--leaf-only", action="store_true",
                        help="Restrict --find to leaf nodes only")
    p_read.add_argument("--include-skipped", action="store_true",
                        dest="include_skipped",
                        help=("Use with --decompose-candidates / --distill-candidates / "
                              "--redistribute-candidates. Returns {candidates, skipped} "
                              "where skipped lists {node_key, skip_reason} for each "
                              "pre-filter rejection. Feeds /tree maintain instrumentation. "
                              "With --shrink-candidates adds a per-op `skipped` map."))
    p_read.add_argument("--op", choices=SHRINK_OPS, default=None,
                        help="Use with --shrink-candidates: one op only (default: all four)")
    p_read.add_argument("--mode", choices=MAINTAIN_MODES, default=None,
                        help="Use with --maintain-plan: whose caps to print (default: standard)")
    p_read.add_argument("--by-l1", action="store_true", dest="by_l1",
                        help=("Use with --stats. Adds per-L1 breakdown: structural "
                              "mass, retrieval volume, utility aggregates, mean "
                              "confidence, capability-level distribution. Feeds "
                              "l1-skew-check.py and /fresh-eyes-tree (S1)."))

    # update
    p_update = subparsers.add_parser("update", help="Update tree data")
    update_group = p_update.add_mutually_exclusive_group(required=True)
    update_group.add_argument("--set", nargs=3, metavar=("KEY", "FIELD", "VALUE"),
                              help="Update a single node field")
    update_group.add_argument("--add-child", type=str, metavar="PARENT_KEY",
                              help="Register child node (stdin JSON)")
    update_group.add_argument("--remove-child", nargs=2, metavar=("PARENT", "CHILD"),
                              help="Deregister child and remove node")
    update_group.add_argument("--increment", nargs=2, metavar=("KEY", "FIELD"),
                              help="Atomic increment of numeric field")
    update_group.add_argument("--batch", action="store_true",
                              help="Batch update: read JSON operations from stdin")
    update_group.add_argument("--propagate", type=str, metavar="KEY",
                              help="Propagate confidence up parent chain from node")
    update_group.add_argument("--reconcile-capabilities", action="store_true",
                              dest="reconcile_capabilities",
                              help="One-shot: recompute capability_level for every node from its confidence vs competence_mapping thresholds")
    update_group.add_argument("--reparent", nargs=2, metavar=("NODE", "NEW_PARENT"),
                              help="Move node to new parent (YAML only; reports file moves)")
    update_group.add_argument("--record-maintenance", action="store_true",
                              dest="record_maintenance",
                              help="Record /tree maintain completion in the top-level maintenance block")
    p_update.add_argument("--backlog-mode", action="store_true",
                          dest="backlog_mode",
                          help="Use with --record-maintenance: also set last_backlog_mode_at (caller indicates backlog mode was used)")
    p_update.add_argument("--stop-mode", action="store_true",
                          dest="stop_mode",
                          help="Use with --record-maintenance: also set last_stop_mode_at (caller indicates stop-mode small-budget caps were used; see tree.yaml stop_mode_caps)")
    p_update.add_argument("--with-run-record", action="store_true",
                          dest="with_run_record",
                          help=("Use with --record-maintenance: read LLM-reported "
                                "action-phase counts from stdin JSON and append "
                                "a full run record to world/tree-maintenance-log.jsonl. "
                                "Expected stdin shape: "
                                "{mode, started_at, decompose:{actioned, skipped_by_reason, ...}, "
                                "distill:{...}, redistribute:{...}, split:{...}, ...}."))
    p_update.add_argument("--no-dedup", action="store_true",
                          help="Bypass the pre-create duplicate gate (use for trusted batch ops only)")
    p_update.add_argument("--accept-overflow", type=str, metavar="JUSTIFICATION",
                          dest="accept_overflow",
                          help="Acknowledge child-cap violation and write a tree-debt entry. Required text is free-form; reflect-maintain will surface the entry as an actionable grooming task.")
    p_update.add_argument("--encoding-source", type=str, default=None,
                          dest="encoding_source",
                          help=("S9: optional attribution string for the L1 pick log "
                                "(e.g., 'aspirations-state-update-step-8', "
                                "'encode-session-lane-1', 'tree-maintain-sprout'). "
                                "Used by --add-child / --batch / --reparent. "
                                "Auto-logged regardless; this enriches the entry."))
    p_update.add_argument("--encoding-reason", type=str, default=None,
                          dest="encoding_reason",
                          help=("S9: optional one-line reason for the L1 pick log "
                                "(e.g., 'new audit-pattern node clusters under system'). "
                                "Used alongside --encoding-source for richer signal."))

    args = parser.parse_args()

    dispatch = {
        "read": cmd_read,
        "update": cmd_update,
    }

    try:
        dispatch[args.command](args)
    except SystemExit:
        raise
    except Exception as e:
        print("Error: " + str(e), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
