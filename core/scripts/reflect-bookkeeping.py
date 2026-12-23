#!/usr/bin/env python3
"""Reflect bookkeeping — Tier 1a hot-path extraction.

Consolidates the pure-arithmetic / deterministic work from
reflect-on-outcome/SKILL.md Steps 2.5b, 2.7, 7.5, 7.5b, 7.6c, 7.7, 7.7f
and the batch-micro mode into a single subcommand-dispatched Python.

Plan: ~/.claude/plans/i-had-one-agent-luminous-reddy.md (Tier 1a #2).

Subcommands (all JSON stdout):
  encoding-score         — Step 2.7 Hippocampal Gate (pure arithmetic); with
                           --violation-cause / --domain-class-of it also
                           counts violations.md and looks up the tree class
  convention-routing     — Step 2.5b classification (signal-word + recurrence)
  dual-classification    — Step 7.6c confidence+outcome → class
  entity-normalize       — Step 7.5b entity tokenization + normalization
  context-gap            — Step 7.7 missed tree_nodes/pattern_signatures cross-ref
  utilization-delta      — Step 7.7f per-item increment payload builder
  experience-usefulness  — Step 7.7f experience times_useful/times_noise bumps,
                           spooled per owner store (stdin: JSON list of
                           {id, owner, useful}); --retrieved (replay Step 4)
                           adds retrieval_count +1 and flushes at once
  surprise-recalibrate   — review-hypotheses Step 4.3 (E10): lower consulted
                           nodes' confidence in one tree batch (stdin: keys)
  batch-micro            — Batch mode: aggregate micro_hypotheses array;
                           with --apply --cycle-id ID it also counts the settled
                           micros into pipeline meta micro_hypothesis_stats and
                           prunes them from the slot (g-378-18801); with
                           --enqueue it queues each promoted surprise on
                           encoding_queue (skipping one already queued); with
                           --journal (beside --apply) it appends the Step 5
                           journal block through journal-append.sh --block
  micro-settle           — Mark outcome + surprise on micros in the WM slot
                           (stdin: JSON list of {claim_prefix, outcome, evidence})
  micro-void             — Give an unsettled micro an exit that is not a score
                           (g-115-16985): --older-than-days N voids micros past
                           a stated age; --resolvers-gone voids micros whose
                           resolves_when/consumer name only goals that are gone
                           or terminal-and-gone. Writes nothing with --dry-run.
  run-all                — Cascade encoding-score + dual-classification in one call

Exit codes: 0=ok, 1=advisory signal (flags non-empty), 2=input error,
3=an apply or settle was refused or is incomplete (a store may be partly
written; the payload's applied field says which, and re-running the same
command counts nothing twice), or encoding-score --violation-cause could not
read violations.md (no score; repetition_count is null).
Never blocks; fail-open on every non-critical path.
"""

import argparse
import copy
import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

# : force utf-8 on stdin/stdout/stderr (covers Windows cp1252 fallback
# when callers bypass the _platform.sh PYTHONIOENCODING=utf-8 shim).
from _stdio import reconfigure_stdio  # noqa: E402
# compute_surprise moved to core/scripts/_surprise.py () so the DAEMON
# write path can import the same implementation. Re-exported here unchanged so
# `MOD.compute_surprise` — the surface the rounding/case pins in
# test_reflect_bookkeeping_batch_micro.py assert against — keeps working, and so
# `surprise` subcommand callers need no change. Do NOT re-inline the arithmetic.
from _surprise import compute_surprise  # noqa: E402,F401
reconfigure_stdio()

from _paths import AGENT_DIR, PROJECT_ROOT, CORE_ROOT, WORLD_DIR  # type: ignore
from _fileops import log_script_decision  # type: ignore
from _gate_log import log as _gate_log  # type: ignore
from _runtime_bash import BASH  # type: ignore  # guard-580: never a bare "bash" argv[0]

try:
    import yaml  # type: ignore
except ImportError:
    print("ERROR: PyYAML not installed", file=sys.stderr)
    sys.exit(2)


# =============================================================================
# Shared helpers
# =============================================================================

def _now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _load_yaml(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        with open(p, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or default
    except Exception:  # noqa: BLE001
        return default


def _emit(payload, exit_code=0):
    print(json.dumps(payload, ensure_ascii=False, default=str))
    sys.exit(exit_code)


# =============================================================================
# Step 2.7 — Memory Encoding Score (Hippocampal Gate)
# =============================================================================

DEFAULT_WEIGHTS = {
    "novelty": 0.30,
    "outcome_impact": 0.25,
    "surprise": 0.20,
    "goal_relevance": 0.15,
    "repetition": 0.10,
}


def _load_memory_pipeline():
    """Read core + world memory-pipeline.yaml; world wins on conflict."""
    core_path = Path(PROJECT_ROOT) / "core" / "config" / "memory-pipeline.yaml"
    core = _load_yaml(core_path, {}) or {}

    world_path = Path(WORLD_DIR) / "memory-pipeline.yaml" if WORLD_DIR else None
    world = _load_yaml(world_path, {}) if world_path else {}
    return core, world or {}


def _sibling(name, filename):
    """Load a hyphenated sibling script as a module (it cannot be imported by name)."""
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _count_violations(cause):
    """(count, source, note) for --violation-cause, through source-reliability-record's
    violation_count (the count Step 5 prints). A missing violations.md in a readable
    world is 0 earlier entries; an unset world or an unreadable file is (None,
    "unknown", note), never a 0."""
    world = Path(WORLD_DIR) if WORLD_DIR else None
    if world is None or not world.is_dir():
        return None, "unknown", f"world directory not readable ({WORLD_DIR!r}); violations.md not counted"
    path = world / "knowledge" / "patterns" / "violations.md"
    try:
        srr = _sibling("source_reliability_record", "source-reliability-record.py")
    except Exception as exc:  # noqa: BLE001
        return None, "unknown", f"cannot load the violation counter: {type(exc).__name__}: {exc}"
    if cause not in srr.CAUSES:
        raise ValueError(f"--violation-cause {cause!r} is not one of {', '.join(srr.CAUSES)}")
    try:
        n = srr.violation_count(path, cause)
    except Exception as exc:  # noqa: BLE001  (an undecodable file is a ValueError too)
        return None, "unknown", f"cannot read {path}: {type(exc).__name__}: {exc}"
    if not path.exists():
        return 0, "absent", f"{path} not found: no earlier entries"
    return n, "counted", None


def _tree_domain_class(category):
    """(domain_class, source, note) for --domain-class-of: the category looked up as a
    node key through learning-ratio's load_tree_classes, never classify()'s prefix
    guess. An untagged or absent key is "" (the neutral multiplier); a missing or
    unreadable tree is (None, "unknown", note)."""
    tree = Path(WORLD_DIR) / "knowledge" / "tree" / "_tree.yaml" if WORLD_DIR else None
    if tree is None or not tree.is_file():
        return None, "unknown", f"tree index not found ({tree}); domain_class not looked up"
    try:
        lr = _sibling("learning_ratio", "learning-ratio.py")
        lr.TREE_PATH = tree
        classes = lr.load_tree_classes()
    except Exception as exc:  # noqa: BLE001
        return None, "unknown", f"cannot read {tree}: {type(exc).__name__}: {exc}"
    if category in classes:
        return classes[category], "tree", None
    return "", "absent", None


def cmd_encoding_score(args):
    """Step 2.7 arithmetic. Inputs via flags:
      --novelty [0..1]          LLM-judged
      --outcome-impact [0..1]   LLM-judged
      --surprise [0..10]        from ABC chain
      --goal-relevance [0..1]   LLM-judged (default 1.0 if tied to active goal)
      --repetition-count N      integer count from violations (clamped ×0.1)
      --domain-class STR        optional; looked up in encoding_gate multipliers
      --precision-items N       precision_manifest length → density bonus
      --violation-cause CAT     count CAT's earlier violations.md entries as the
                                repetition count (an explicit --repetition-count wins)
      --domain-class-of KEY     look KEY up as a tree node for its domain_class
                                (an explicit --domain-class wins)
    Without the last two the output is unchanged. With them the result adds the
    resolved values and their source; an unreadable violations.md exits 3 with
    repetition_count null and no score, and an unreadable tree scores neutral with
    domain_class null and a note, so the caller can look either up by hand.
    """
    cause = getattr(args, "violation_cause", None)
    class_of = getattr(args, "domain_class_of", None)
    rep_count = args.repetition_count if args.repetition_count is not None else 0
    domain_class = args.domain_class
    lookup, notes = {}, []
    if cause is not None:
        if args.repetition_count is not None:
            lookup.update(repetition_count=args.repetition_count, repetition_source="flag")
        else:
            try:
                n, src, note = _count_violations(cause)
            except ValueError as exc:
                _emit({"subcommand": "encoding-score", "error": str(exc)}, 2)
            lookup.update(repetition_count=n, repetition_source=src)
            notes += [note] if note else []
            rep_count = n
    if class_of is not None:
        if args.domain_class is not None:
            lookup["domain_class_source"] = "flag"
        else:
            domain_class, src, note = _tree_domain_class(class_of)
            lookup["domain_class_source"] = src
            notes += [note] if note else []
    if lookup.get("repetition_source") == "unknown":
        _emit({"subcommand": "encoding-score", **lookup, "domain_class": domain_class,
               "notes": notes,
               "summary": ("no score: violations.md could not be counted; count this "
                           "cause's entries by hand and pass --repetition-count")}, 3)

    core, world = _load_memory_pipeline()
    gate = (core.get("encoding_gate") or {})
    encode_threshold = gate.get("encode_threshold", 0.40)
    skip_threshold = gate.get("skip_threshold", 0.15)

    core_mul = (gate.get("category_class_multiplier") or {})
    world_gate = (world.get("encoding_gate") or {})
    world_mul = (world_gate.get("category_class_multiplier") or {}) or {}
    effective_mul = {**core_mul, **world_mul}

    novelty = max(0.0, min(1.0, args.novelty))
    outcome_impact = max(0.0, min(1.0, args.outcome_impact))
    surprise = max(0.0, min(10.0, args.surprise)) / 10.0
    goal_relevance = max(0.0, min(1.0, args.goal_relevance))
    repetition = max(0.0, min(1.0, 0.1 * rep_count))

    base_score = (
        novelty * DEFAULT_WEIGHTS["novelty"]
        + outcome_impact * DEFAULT_WEIGHTS["outcome_impact"]
        + surprise * DEFAULT_WEIGHTS["surprise"]
        + goal_relevance * DEFAULT_WEIGHTS["goal_relevance"]
        + repetition * DEFAULT_WEIGHTS["repetition"]
    )

    multiplier = effective_mul.get(domain_class, 1.00) if domain_class else 1.00
    after_multiplier = base_score * multiplier

    # Precision density bonus: added after the multiplier and BEFORE the
    # threshold check, so a precision-rich finding can cross into "encode".
    precision_bonus = 0.0
    if args.precision_items >= 3:
        precision_bonus = 0.10
    elif args.precision_items >= 1:
        precision_bonus = 0.05

    final_score = min(1.0, after_multiplier + precision_bonus)
    encode = final_score >= encode_threshold
    # The three routes Step 2.7 takes: encode_queue, end-of-session review
    # (sensory_buffer), or skip (logged as routine).
    if encode:
        band = "encode"
    elif final_score < skip_threshold:
        band = "skip"
    else:
        band = "review"

    result = {
        "subcommand": "encoding-score",
        "components": {
            "novelty": round(novelty, 4),
            "outcome_impact": round(outcome_impact, 4),
            "surprise": round(surprise, 4),
            "goal_relevance": round(goal_relevance, 4),
            "repetition": round(repetition, 4),
        },
        "base_score": round(base_score, 4),
        "domain_class": domain_class,
        "domain_multiplier": round(multiplier, 4),
        "precision_items": args.precision_items,
        "precision_bonus": round(precision_bonus, 4),
        "final_score": round(final_score, 4),
        "encode_threshold": round(encode_threshold, 4),
        "encode_decision": encode,
        "skip_threshold": round(skip_threshold, 4),
        "band": band,
        "summary": (
            f"score={round(final_score, 3)} "
            f"(base={round(base_score, 3)} × mul={round(multiplier, 2)} "
            f"+ prec={round(precision_bonus, 2)}) "
            f"→ {band.upper()} "
            f"(threshold={round(encode_threshold, 2)})"
        ),
    }
    if lookup:
        result.update(lookup)
        parts = []
        if "repetition_source" in lookup:
            parts.append(f"repetition_count={rep_count} ({lookup['repetition_source']})")
        if "domain_class_source" in lookup:
            parts.append(f"domain_class={domain_class!r} ({lookup['domain_class_source']})")
        result["summary"] += "; " + ", ".join(parts)
        if lookup.get("domain_class_source") == "unknown":
            result["summary"] += " — look the node's domain_class up by hand and re-run with --domain-class"
    if notes:
        result["notes"] = notes
    _emit(result, 0)


# =============================================================================
# Step 7.6c — Dual Classification
# =============================================================================

def cmd_dual_classification(args):
    """Confidence + outcome → process-outcome dual classification."""
    outcome = args.outcome.upper()
    # The --confidence parser default is now a None SENTINEL (so `surprise` can
    # tell omitted from explicit-0.5). This subcommand's historical 0.5 default
    # is preserved HERE, unchanged in behavior — without this coercion the
    # range check below would TypeError on None ().
    conf = args.confidence if args.confidence is not None else 0.5
    if outcome not in ("CONFIRMED", "CORRECTED"):
        _emit({"error": f"outcome must be CONFIRMED or CORRECTED, got {outcome}"}, 2)
    if not (0.0 <= conf <= 1.0):
        _emit({"error": f"confidence must be 0..1, got {conf}"}, 2)

    if outcome == "CONFIRMED" and conf >= 0.60:
        cls = "earned_confirmed"
    elif outcome == "CONFIRMED" and conf < 0.60:
        cls = "lucky_confirmed"
    elif outcome == "CORRECTED" and conf >= 0.60:
        cls = "unlucky_corrected"
    else:
        cls = "deserved_corrected"

    process_quality = conf if outcome == "CONFIRMED" else (1.0 - conf)

    _emit({
        "subcommand": "dual-classification",
        "outcome": outcome,
        "confidence": conf,
        "dual_classification": cls,
        "process_quality": round(process_quality, 4),
        "summary": f"{cls} (conf={conf}, process_quality={round(process_quality, 3)})",
    }, 0)


# =============================================================================
# Step 2.5b — Convention Routing Check
# =============================================================================

UNIVERSAL_WORDS = ("always", "every goal", "before any", "after every", "every time")
PROCEDURAL_WORDS = (
    "run", "execute", "pull", "commit", "push", "test", "scan",
    "review", "verify", "deploy", "rebase", "build",
)
PRE_WORDS = ("before executing", "before starting", "prerequisite", "check first", "pull latest")
POST_WORDS = ("after executing", "after finishing", "commit", "push", "clean up", "record", "verify result")


def _contains_any(text, words):
    t = text.lower()
    return any(w in t for w in words)


MAX_STEPS_KEY = "modifiable.convention_learning.max_steps_per_convention.default"
DEFAULT_MAX_STEPS = 8


def _max_steps_per_convention(get=None):
    """The cost gate's step limit, read through config-get. aspirations.yaml keeps
    it as one flat dotted key under `modifiable:` holding {min, max, default}, so a
    nested .get() chain never found it and the gate always used 8. 8 stays the
    answer only when the key is absent or the config can't be read (fail-open)."""
    try:
        if get is None:
            spec = importlib.util.spec_from_file_location(
                "config_get", Path(__file__).resolve().parent / "config-get.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            get = mod.get
        v = get("aspirations.yaml", [MAX_STEPS_KEY])["values"].get(MAX_STEPS_KEY)
        return DEFAULT_MAX_STEPS if v is None else int(v)
    except Exception:  # noqa: BLE001
        return DEFAULT_MAX_STEPS


def cmd_convention_routing(args):
    """Classify a lesson text as convention-worthy or keep-as-guardrail."""
    lesson_text = args.lesson or sys.stdin.read().strip()
    if not lesson_text:
        _emit({"error": "empty lesson text"}, 2)

    is_universal = _contains_any(lesson_text, UNIVERSAL_WORDS)
    is_procedural = _contains_any(lesson_text, PROCEDURAL_WORDS)
    maps_to_pre = _contains_any(lesson_text, PRE_WORDS)
    maps_to_post = _contains_any(lesson_text, POST_WORDS)

    if not (is_universal and is_procedural and (maps_to_pre or maps_to_post)):
        # gate_id MUST match core/config/gates.yaml id.
        # noop: signal-word filter failed → no real promotion classification performed.
        _gate_log("reflect-convention-routing", "noop",
                  caller="reflect-bookkeeping.py:cmd_convention_routing",
                  trigger_matched=None,
                  payload=lesson_text[:200],
                  extra={"is_universal": is_universal, "is_procedural": is_procedural,
                         "maps_to_pre": maps_to_pre, "maps_to_post": maps_to_post})
        _emit({
            "subcommand": "convention-routing",
            "route": "keep_as_guardrail",
            "is_universal": is_universal,
            "is_procedural": is_procedural,
            "maps_to_pre": maps_to_pre,
            "maps_to_post": maps_to_post,
            "summary": "lesson stays as guardrail (not universal/procedural enough)",
        }, 0)

    target = "pre-execution" if maps_to_pre else "post-execution"

    # Cost gate check
    conv_path = Path(WORLD_DIR) / "conventions" / f"{target}.md" if WORLD_DIR else None
    current_step_count = 0
    if conv_path and conv_path.exists():
        with open(conv_path, "r", encoding="utf-8") as f:
            current_step_count = sum(1 for ln in f if ln.startswith("## Step"))

    max_steps = _max_steps_per_convention()

    if current_step_count >= max_steps:
        # pass: classification ran, signal words matched, but cost-gated to keep-as-guardrail.
        _gate_log("reflect-convention-routing", "pass",
                  caller="reflect-bookkeeping.py:cmd_convention_routing",
                  trigger_matched=f"target:{target}",
                  payload=lesson_text[:200],
                  extra={"reason": "step_limit_hit", "step_count": current_step_count,
                         "max_steps": max_steps})
        _emit({
            "subcommand": "convention-routing",
            "route": "keep_as_guardrail",
            "target_convention": target,
            "current_step_count": current_step_count,
            "max_steps": max_steps,
            "summary": f"at step limit ({current_step_count}/{max_steps}) — keeping as guardrail",
        }, 0)

    recurrence = args.recurrence_count
    if recurrence >= 2:
        decision = "auto_apply_promote"
    else:
        decision = "propose_pending_reinforcement"

    # block: gate's active assertion — promote to convention (FP-cost path).
    _gate_log("reflect-convention-routing", "block",
              caller="reflect-bookkeeping.py:cmd_convention_routing",
              trigger_matched=f"target:{target}",
              payload=lesson_text[:200],
              extra={"route": decision, "target_convention": target,
                     "recurrence_count": recurrence,
                     "step_count": current_step_count, "max_steps": max_steps,
                     "would_block": True})
    _emit({
        "subcommand": "convention-routing",
        "route": decision,
        "target_convention": target,
        "current_step_count": current_step_count,
        "max_steps": max_steps,
        "recurrence_count": recurrence,
        "is_universal": is_universal,
        "is_procedural": is_procedural,
        "summary": (
            f"promote to {target} convention (recurrence={recurrence})"
            if decision == "auto_apply_promote"
            else f"propose pending {target} step (recurrence={recurrence})"
        ),
    }, 0)


# =============================================================================
# Step 7.5b — Entity Extraction + Normalization
# =============================================================================

ENTITY_CHAR_RE = re.compile(r"[^\w\s-]")


def _normalize(name):
    """Entity → lowercase-kebab-case."""
    s = ENTITY_CHAR_RE.sub(" ", name)
    s = re.sub(r"\s+", "-", s.strip().lower())
    return s.strip("-")


def cmd_entity_normalize(args):
    """Read one entity per line on stdin (or --entities); emit normalized tokens."""
    if args.entities:
        raw = args.entities
    else:
        raw = sys.stdin.read()
    tokens = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        norm = _normalize(line)
        if norm:
            tokens.append({"original": line, "normalized": norm})
    _emit({
        "subcommand": "entity-normalize",
        "count": len(tokens),
        "entities": tokens,
        "summary": f"normalized {len(tokens)} entities",
    }, 0)


# =============================================================================
# Step 7.7 — Context Gap Analysis
# =============================================================================

def cmd_context_gap(args):
    """Compare consulted context against available resources in the category.

    Inputs:
      --hypothesis-category STR       e.g. "fiscal-policy"
      --consulted-nodes JSON          array of tree-node IDs that WERE read
      --consulted-signatures JSON     array of sig-NNN IDs that WERE checked
      --outcome STR                   CONFIRMED | CORRECTED

    Output:
      tree_index_read, missed_tree_nodes, missed_tree_node_channels (how each
      candidate matched), missed_pattern_signatures, context_gap_count,
      encoding_bonus (0.15 if CORRECTED and gaps), learning_signal

    The missed lists are candidates: the caller judges which are relevant.
    """
    consulted_nodes = set(json.loads(args.consulted_nodes or "[]"))
    consulted_sigs = set(json.loads(args.consulted_signatures or "[]"))
    category = args.hypothesis_category

    # Enumerate available tree nodes in this category. _tree.yaml is
    # {"nodes": {<key>: {...}}} and tree.py writes no `id` or `category` field
    # on a node, so the old walk (category field == cat AND an id) matched
    # nothing on a tree that tree.py wrote: missed_tree_nodes was always [].
    # Match with the same strategies retrieve.sh uses for a category
    # (tree_match._match_nodes: exact key, key/summary/topic substring, entity
    # index, word prefix). Strategy 4 needs every node's .md front matter, so
    # it gets an empty concept index here. A node that does carry a `category`
    # field equal to the category still counts.
    available_nodes = []
    node_channels = {}
    tree_index_read = False
    tree_path = Path(WORLD_DIR) / "knowledge" / "tree" / "_tree.yaml" if WORLD_DIR else None
    if tree_path and tree_path.exists():
        tree = _load_yaml(tree_path, {}) or {}
        nodes = tree.get("nodes") if isinstance(tree, dict) else None
        if isinstance(nodes, dict):
            tree_index_read = True
            nodes = {k: v for k, v in nodes.items() if isinstance(v, dict)}
            from tree_match import _match_nodes  # type: ignore
            entity_index = tree.get("entity_index") or {}
            _, _, channels = _match_nodes(category, nodes, entity_index, {})
            node_channels.update(channels)
            for key, node in nodes.items():
                if node.get("category") == category and key not in node_channels:
                    node_channels[key] = "category_field"
            available_nodes = [k for k in nodes if k in node_channels]

    # Enumerate available pattern signatures in this category (best-effort)
    available_sigs = []
    try:
        sig_path = Path(WORLD_DIR) / "pattern-signatures.jsonl" if WORLD_DIR else None
        if sig_path and sig_path.exists():
            with open(sig_path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        sig = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if sig.get("status") != "active":
                        continue
                    conds = sig.get("conditions") or {}
                    if (isinstance(conds, dict) and conds.get("category") == category) \
                            or category in str(conds):
                        available_sigs.append(sig.get("id"))
    except Exception:  # noqa: BLE001
        pass

    missed_nodes = [n for n in available_nodes if n not in consulted_nodes]
    missed_sigs = [s for s in available_sigs if s and s not in consulted_sigs]

    outcome = (args.outcome or "").upper()
    gaps_found = bool(missed_nodes or missed_sigs)
    encoding_bonus = 0.15 if (outcome == "CORRECTED" and gaps_found) else 0.0

    if outcome == "CORRECTED" and gaps_found:
        signal = "gap_contributed_to_corrected"
    elif outcome == "CONFIRMED" and not gaps_found:
        signal = "full_context_correlated_confirmed"
    else:
        signal = "no_strong_signal"

    _emit({
        "subcommand": "context-gap",
        "hypothesis_category": category,
        "consulted_nodes_count": len(consulted_nodes),
        "consulted_signatures_count": len(consulted_sigs),
        "tree_index_read": tree_index_read,
        "missed_tree_nodes": missed_nodes,
        "missed_tree_node_channels": {n: node_channels[n] for n in missed_nodes},
        "missed_pattern_signatures": missed_sigs,
        "context_gap_count": len(missed_nodes) + len(missed_sigs),
        "outcome": outcome,
        "learning_signal": signal,
        "encoding_bonus": encoding_bonus,
        "summary": (
            f"{len(missed_nodes)} missed node(s), {len(missed_sigs)} missed signature(s); "
            f"signal={signal}"
        ),
    }, 0)


# =============================================================================
# Step 7.7f — Utilization Delta Builder
# =============================================================================

def cmd_utilization_delta(args):
    """Build per-item increment payloads from deliberation metadata.

    Input JSON on stdin (or --deliberation):
      {
        "loaded_items": [{"id": "rb-001", "kind": "rb"}, {"id": "guard-042", "kind": "guard"}],
        "active_ids": ["rb-001"],
        "skipped_ids": ["guard-042"],
        "most_valuable_source": "rb:rb-001",
        "least_valuable_source": "guard:guard-042"
      }

    Output: array of {id, kind, increments: [times_active|times_skipped|...]}
    Read-only by default. With --apply it also runs every increment itself,
    one reasoning-bank-increment.sh / guardrails-increment.sh call per
    (id, field), picked by the id's prefix, so reflect-on-outcome Step 7.7f
    is one call instead of one per item. A loaded item may carry "key" (the
    content key its add printed); it is passed as --expect-key so a renumbered
    id cannot credit another record (g-115-15964).
    """
    raw = args.deliberation or sys.stdin.read()
    if not raw.strip():
        _emit({"error": "empty deliberation input"}, 2)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        _emit({"error": f"invalid JSON: {e}"}, 2)

    active_set = set(data.get("active_ids") or [])
    skipped_set = set(data.get("skipped_ids") or [])
    mv = data.get("most_valuable_source") or ""
    lv = data.get("least_valuable_source") or ""

    def parse_ref(s):
        if ":" in s:
            layer, ident = s.split(":", 1)
            return layer.strip(), ident.strip()
        return "", s.strip()

    mv_layer, mv_id = parse_ref(mv)
    lv_layer, lv_id = parse_ref(lv)

    deltas = []
    for item in data.get("loaded_items") or []:
        iid = item.get("id")
        kind = item.get("kind", "rb")
        increments = []
        if iid in active_set:
            increments.append("utilization.times_active")
        if iid in skipped_set:
            increments.append("utilization.times_skipped")
        if iid == mv_id:
            increments.append("utilization.times_helpful")
        if iid == lv_id:
            increments.append("utilization.times_noise")
        if increments:
            deltas.append({"id": iid, "kind": kind, "increments": increments})

    if args.apply and (args.cycle_id is not None or args.init_stats):
        _emit({"error": "apply_flag_not_for_utilization_delta",
               "detail": "--cycle-id and --init-stats belong to batch-micro --apply"}, 2)
    payload = {
        "subcommand": "utilization-delta",
        "delta_count": len(deltas),
        "deltas": deltas,
        "summary": f"{len(deltas)} items have utilization deltas to apply",
    }
    if not args.apply:
        _emit(payload, 0)
    keys = {item.get("id"): item.get("key") for item in data.get("loaded_items") or []}
    applied, failed = _apply_utilization_deltas(deltas, keys)
    payload.update({
        "applied": applied,
        "failed": failed,
        "summary": f"{len(applied)} increments applied, {len(failed)} failed",
    })
    _emit(payload, 0 if not failed else 3)


UTILIZATION_WRAPPERS = (("rb-", "reasoning-bank-increment.sh"),
                        ("guard-", "guardrails-increment.sh"))


def _apply_utilization_deltas(deltas, keys):
    """Run each increment through its store's wrapper; return (applied, failed)."""
    applied, failed = [], []
    for delta in deltas:
        iid = str(delta.get("id") or "")
        wrapper = next((w for prefix, w in UTILIZATION_WRAPPERS if iid.startswith(prefix)), None)
        for field in delta.get("increments") or []:
            if wrapper is None:
                failed.append({"id": iid, "field": field, "error": "unknown_store_id"})
                continue
            argv = [iid, field]
            if keys.get(iid):
                argv += ["--expect-key", str(keys[iid])]
            try:
                rc, out, err = _run_wrapper(wrapper, *argv)
            except _ApplyError as exc:
                failed.append({"id": iid, "field": field, "error": exc.code, "detail": exc.detail})
                continue
            if rc != 0:
                failed.append({"id": iid, "field": field, "error": f"rc={rc}",
                               "detail": (err or out).strip()[-300:]})
                continue
            applied.append({"id": iid, "field": field, "spooled": '"spooled": true' in out})
    return applied, failed


# =============================================================================
# review-hypotheses Step 4.3 (E10) — surprise recalibration of consulted nodes
# =============================================================================

RECAL_SURPRISE_FLOOR = 7
RECAL_STEP = 0.05


def _recal_node_ops(key, new_confidence):
    return [
        {"op": "set", "key": key, "field": "confidence", "value": new_confidence},
        {"op": "set", "key": key, "field": "last_update_trigger",
         "value": "surprise-recalibration"},
    ]


def cmd_surprise_recalibrate(args):
    """Lower the consulted tree nodes' confidence after a surprising correction.

    review-hypotheses Step 4.3 (E10), run only after the resolution move
    succeeded. Stdin: a JSON list of tree node keys (the resolved record's
    context_consulted.tree_nodes_read). With --surprise >= 7 and --outcome
    CORRECTED, each node that reads back is lowered by 0.05 (floor 0.0, rounded
    to 2 places), and every change goes out in ONE tree-update.sh --batch call
    stamped last_update_trigger=surprise-recalibration. Any other surprise or
    outcome is a no-op (applies: false).

    Fail-open like the hand loop it replaces: a node that will not read is
    skipped and listed, a node already at the floor is skipped, and if the one
    batch is refused each node is retried alone so one bad key cannot cost the
    rest. The resolution is already recorded, so nothing here undoes it.
    Exit 0 when every eligible node landed, 1 when any was skipped for an error
    or failed to write, 2 on bad input.
    """
    outcome = (args.outcome or "").strip().upper()
    raw = sys.stdin.read()
    try:
        keys = json.loads(raw) if raw.strip() else []
    except json.JSONDecodeError as e:
        _emit({"error": f"invalid JSON: {e}"}, 2)
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        _emit({"error": "expected a JSON list of tree node keys"}, 2)

    base = {"subcommand": "surprise-recalibrate", "surprise": args.surprise,
            "outcome": outcome}
    if args.surprise < RECAL_SURPRISE_FLOOR or outcome != "CORRECTED" or not keys:
        _emit({**base, "applies": False, "recalibrated": [],
               "summary": "no recalibration: needs surprise >= 7, outcome "
                          "CORRECTED and at least one node read"}, 0)

    changes, at_floor, unreadable = [], [], []
    for key in dict.fromkeys(k.strip() for k in keys if k.strip()):
        try:
            rc, out, err = _run_wrapper("tree-read.sh", "--node", key)
            node = json.loads(out) if rc == 0 else None
        except (_ApplyError, json.JSONDecodeError):
            node = None
        if not isinstance(node, dict):
            unreadable.append(key)
            continue
        old = node.get("confidence")
        old = float(old) if isinstance(old, (int, float)) and not isinstance(old, bool) else 0.0
        new = max(0.0, round(old - RECAL_STEP, 2))
        if new == old:
            at_floor.append(key)
            continue
        changes.append({"key": key, "old": old, "new": new})

    failed = []
    if changes:
        ops = [op for c in changes for op in _recal_node_ops(c["key"], c["new"])]
        try:
            rc, _, _ = _run_wrapper("tree-update.sh", "--batch",
                                    stdin=json.dumps({"operations": ops}))
        except _ApplyError:
            rc = 1
        if rc != 0:
            for c in changes:
                try:
                    rc1, _, _ = _run_wrapper(
                        "tree-update.sh", "--batch",
                        stdin=json.dumps({"operations": _recal_node_ops(c["key"], c["new"])}))
                except _ApplyError:
                    rc1 = 1
                if rc1 != 0:
                    failed.append(c["key"])
    landed = [c for c in changes if c["key"] not in failed]
    _emit({**base, "applies": True, "recalibrated": landed,
           "at_floor": at_floor, "unreadable": unreadable, "failed": failed,
           "summary": (f"{len(landed)} node(s) recalibrated, {len(at_floor)} at "
                       f"the floor, {len(unreadable)} unreadable, "
                       f"{len(failed)} failed to write")},
          1 if (unreadable or failed) else 0)


# =============================================================================
# Step 7.7f — experience usefulness counters, through the stats spool
# =============================================================================

_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _experience_store_for(owner):
    """The experience.jsonl a reflected record lives in, or None.

    No owner, or the bound agent's own name, resolves through AGENT_DIR (so the
    MIND_AGENT_DIR test seam holds). Any other owner resolves through
    agent_dir(owner): the store Step 1 loaded the record from (g-115-5423).
    A name that is not a plain agent name resolves to None, never a path.
    """
    own = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    if not owner or owner == own:
        return (AGENT_DIR / "experience.jsonl") if AGENT_DIR else None
    if not _OWNER_RE.match(owner):
        return None
    from _paths import agent_dir  # type: ignore
    return agent_dir(owner) / "experience.jsonl"


def cmd_experience_usefulness(args):
    """Spool Step 7.7f's per-experience usefulness bumps in one call.

    Input JSON on stdin: a list (or {"records": [...]}) of
      {"id": "exp-...", "owner": "<agent>" (optional), "useful": true|false}
    useful=true adds 1 to retrieval_stats.times_useful, false to times_noise.

    Each bump goes to the machine-local spool beside the OWNER's store
    (_experience_stats_spool.record), and each touched store gets one
    rate-limited flush, so the counters land in one locked write per store per
    interval instead of a read plus a whole-store update per record. The same
    contracts as utilization-feedback's experience writer apply at drain time:
    a record with no retrieval_stats block is skipped, an id no longer in the
    store is dropped and reported, and a box without the owner's runner claim
    drops the batch loudly (status no_claim). The counter is advisory, so
    nothing here is retried.

    Exit 0 when every bump was spooled, 1 when any was not (listed under
    not_delivered), 2 on bad input.

    --retrieved (replay Step 4): each item also spools retrieval_count +1, so
    the fold sets last_retrieved and gives a record with no retrieval_stats a
    block, as the per-record code it replaces did. Only the bound agent's
    store is bumped: an item naming another owner is not delivered. The flush
    is forced, so the counters land at call time as before (a rate-limited
    flush would leave retrieval_count stale for up to an interval while the
    archive sweep archives on retrieval_count == 0). Every spooled id the
    flush did not confirm as bumped is named under not_bumped with its
    reason, and exits 1.
    """
    retrieved = bool(getattr(args, "retrieved", False))
    raw = sys.stdin.read()
    if not raw.strip():
        _emit({"error": "empty input: expected a JSON list of {id, owner, useful}"}, 2)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        _emit({"error": f"invalid JSON: {e}"}, 2)
    if isinstance(data, dict):
        data = data.get("records")
    if not isinstance(data, list):
        _emit({"error": "expected a JSON list of {id, owner, useful}"}, 2)

    import _experience_stats_spool as _es  # type: ignore

    spooled = []
    not_delivered = []
    stores = {}
    lines = 0
    own = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    for item in data:
        if not isinstance(item, dict) or not item.get("id") \
                or not isinstance(item.get("useful"), bool):
            not_delivered.append({"item": item, "reason": "needs id and a "
                                  "true/false useful"})
            continue
        rec_id = item["id"]
        owner = item.get("owner") or ""
        if retrieved and owner and owner != own:
            not_delivered.append({"id": rec_id, "owner": owner,
                                  "reason": "--retrieved bumps only this "
                                  "agent's store"})
            continue
        store = _experience_store_for(owner)
        if store is None:
            not_delivered.append({"id": rec_id, "owner": owner,
                                  "reason": "owner is not an agent name"})
            continue
        counter = "times_useful" if item["useful"] else "times_noise"
        if retrieved and not _es.record(store, rec_id, "retrieval_count"):
            not_delivered.append({"id": rec_id, "owner": owner,
                                  "reason": "spool append failed (store dir "
                                  "absent on this box?)"})
            continue
        if _es.record(store, rec_id, counter):
            spooled.append({"id": rec_id, "owner": owner or None,
                            "counter": counter})
            stores.setdefault(str(store), owner or None)
            lines += 2 if retrieved else 1
        elif retrieved:
            # Its retrieval_count line is already spooled; the flush lands it.
            not_delivered.append({"id": rec_id, "owner": owner,
                                  "reason": f"retrieval_count spooled; the "
                                  f"{counter} append failed"})
            stores.setdefault(str(store), owner or None)
            lines += 1
        else:
            not_delivered.append({"id": rec_id, "owner": owner,
                                  "reason": "spool append failed (store dir "
                                  "absent on this box?)"})

    flushes = []
    not_bumped = []
    for store, owner in stores.items():
        result = _es.flush(Path(store), force=retrieved)
        flushes.append({"owner": owner, "status": result.get("status"),
                        **{k: v for k, v in result.items() if k != "status"}})
        if retrieved:
            not_bumped = _retrieved_not_bumped(
                result, list(dict.fromkeys(i["id"] for i in spooled)), lines)

    payload = {
        "subcommand": "experience-usefulness",
        "spooled": len(spooled),
        "items": spooled,
        "not_delivered": not_delivered,
        "flushes": flushes,
        "summary": (f"{len(spooled)} usefulness bump(s) spooled; "
                    f"{len(not_delivered)} not delivered"),
    }
    if retrieved:
        payload["retrieved"] = True
        payload["not_bumped"] = not_bumped
        payload["summary"] = (f"{len(spooled)} usefulness bump(s) spooled with "
                              f"retrieval_count; {len(not_delivered)} not "
                              f"delivered; {len(not_bumped)} not confirmed "
                              f"bumped")
    _emit(payload, 1 if (not_delivered or not_bumped) else 0)


def _retrieved_not_bumped(result, ids, lines):
    """Every id a forced flush did not confirm as bumped, with the reason.

    `lines` is how many spool lines this call appended. A flush that drained
    fewer increments than that ran after another flush took this call's lines,
    so it cannot say whether they landed, and says so instead of reading clean.
    """
    status = result.get("status")
    taken = "a concurrent flush took this call's spool lines; landing not confirmed"
    if status == "flushed":
        missing = set(result.get("missing") or [])
        out = [{"id": i, "reason": "not in this agent's experience store; its "
                "deltas were dropped"} for i in ids if i in missing]
        if (result.get("increments") or 0) < lines:
            out += [{"id": i, "reason": taken} for i in ids if i not in missing]
        return out
    if status == "no_claim":
        reason = "dropped: this box does not hold the runner claim"
    elif status == "empty":
        reason = taken
    else:
        reason = f"flush {status}: spooled, not landed yet"
    return [{"id": i, "reason": reason} for i in ids]


# =============================================================================
# Batch Micro Mode — aggregate micro_hypotheses array
# =============================================================================

def _read_micro_hypotheses():
    """Read micro_hypotheses slot from working-memory.yaml."""
    return _read_wm_slot("micro_hypotheses")


def _read_wm_slot(name):
    """Read one list slot from working-memory.yaml ([] when absent)."""
    if AGENT_DIR is None:
        return []
    from wm import wm_path as _resolve_wm_path  # Phase 1A per-Body WM routing ()
    wm = _resolve_wm_path()
    if not wm.exists():
        return []
    data = _load_yaml(wm, {}) or {}
    # Slots live under the top-level `slots:` map in the live WM layout — the
    # old top-level read returned None for every invocation, so batch-micro
    # always early-exited with "no micro-hypotheses to process" ().
    # Keep the top-level read as fallback for pre-slots layouts.
    slots = data.get("slots")
    if isinstance(slots, dict) and slots.get(name) is not None:
        return slots.get(name) or []
    return data.get(name) or []


# compute_surprise now lives in core/scripts/_surprise.py and is imported at the
# top of this module (). It moved so the DAEMON write path
# (mind_api/src/world/pipeline_write.py::_normalize_record) can import the SAME
# implementation and DERIVE the stored value instead of accepting whatever the
# caller supplied — 40.4% of scoreable stored values disagreed with this
# function before that change. The arithmetic is unaltered by the move.


def cmd_surprise(args):
    """Emit the surprise score for one outcome/confidence pair."""
    # --confidence must be given EXPLICITLY here: silently scoring an omitted
    # confidence off a shared default would return a plausible-looking wrong
    # answer. Detection is by None sentinel, NOT by scanning sys.argv for the
    # bare "--confidence" token -- that sniff falsely refused the equals form
    # (`--confidence=0.9`), which argparse accepts and which appears in argv as
    # a single joined token. Caught by fresh-eyes on this same iteration
    # (); the sentinel has no such blind spot because it reads what
    # argparse actually parsed rather than re-parsing argv by hand.
    if args.confidence is None:
        _emit(
            {
                "error": "missing_confidence",
                "detail": "surprise requires --confidence explicitly; "
                "defaulting it would silently score a midpoint",
            },
            exit_code=2,
        )
        return
    # Range-validate, mirroring cmd_dual_classification (the sibling consumer
    # of this same flag). Without it a confidence of 5.0 scores surprise=50 and
    # trips every >=7 promotion gate downstream.
    if not (0.0 <= args.confidence <= 1.0):
        _emit(
            {"error": f"confidence must be 0..1, got {args.confidence}"},
            exit_code=2,
        )
        return
    surprise = compute_surprise(args.outcome, args.confidence)
    _emit(
        {
            "subcommand": "surprise",
            "outcome": args.outcome,
            "confidence": args.confidence,
            "surprise": surprise,
            "high_surprise": surprise >= 7,
        }
    )


def _micro_outcome(m):
    """Micro-hypothesis outcome, normalised to lower case.

    The sibling pipeline reader (`_reflectable.is_reflectable`) upper-cases
    before comparing, so it accepts either case. This module compared against
    bare lowercase literals while the settled/pending split at the writeback
    filter keys on `is None`, which is case-AGNOSTIC. So a micro written with
    the uppercase outcome that `_reflectable.REFLECTABLE_OUTCOMES` documents was
    PRUNED as settled by one predicate and counted as ZERO by the other --
    destroying the accuracy signal with no error and no weird number
    (guard-4695; rb-301 filter-predicate divergence). Measured 2026-09-11
    (zeta): 2 settled micros scored 0 confirmed / 0 corrected.
    """
    return str(m.get("outcome") or "").lower()


def _micro_confidence(value):
    """A micro's confidence as a finite float, or None when it holds no number.

    Rows appended from a tab-separated file hold strings ("0.85"): those are read as their number,
    so one string row no longer fails every batch (g-378-19601). A bool or other text is no number.
    """
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def cmd_batch_micro(args):
    """Process the entire micro_hypotheses array as one batch.

    --apply --cycle-id ID (g-378-18801) also does what the caller used to do by
    hand with this payload: counts the settled micros into pipeline meta
    micro_hypothesis_stats (each micro once, a DERIVED total, sessions_with_micros
    once per cycle), rewrites last_session_stats, prunes the counted micros from
    the slot and reads both back. It reads the live slot, never stdin (guard-5959).
    """
    apply = bool(getattr(args, "apply", False))
    cycle_id = getattr(args, "cycle_id", None)
    init_stats = bool(getattr(args, "init_stats", False))
    journal = bool(getattr(args, "journal", False))
    refusal = _apply_flags_refusal(apply, cycle_id, init_stats)
    if not refusal and journal and not apply:
        refusal = {"error": "journal_flag_without_apply",
                   "detail": "--journal writes the journal block of an applied batch; pass it with --apply"}
    if refusal:
        _emit({"subcommand": "batch-micro", **refusal}, 2)
        return
    micros = _read_micro_hypotheses()
    if not micros:
        empty = {
            "subcommand": "batch-micro",
            "total": 0,
            "summary": "no micro-hypotheses to process",
            "flags": [],
        }
        if apply:
            empty["applied"] = None
        if getattr(args, "enqueue", False):
            empty["enqueue"] = {"enqueued": 0, "already_queued": 0, "items": []}
        if journal:
            empty["journal"] = "skipped (no micro-hypotheses, so no block)"
        _emit(empty, 0)
        return

    total = len(micros)
    confirmed = sum(1 for m in micros if _micro_outcome(m) == "confirmed")
    corrected = sum(1 for m in micros if _micro_outcome(m) == "corrected")
    unresolved = sum(1 for m in micros if m.get("outcome") is None)
    # : a voided micro is an exit that is not a score — counted in its
    # OWN bucket, never in confirmed/corrected, never in the accuracy denominator.
    voided = sum(1 for m in micros if _micro_outcome(m) == VOIDED_OUTCOME)
    # rb-7837: a partition with no residual drops an out-of-set outcome (EXPIRED,
    # a typo, an empty string) without a trace. Count the residual so the buckets
    # always sum to total, and keep those micros in the slot (see the writeback).
    unrecognised = total - confirmed - corrected - unresolved - voided

    resolved = confirmed + corrected
    accuracy_pct = round(100.0 * confirmed / resolved, 2) if resolved else None

    by_category = {}
    for m in micros:
        cat = m.get("category", "uncategorized")
        b = by_category.setdefault(
            cat, {"total": 0, "confirmed": 0, "corrected": 0, "accuracy_pct": None})
        b["total"] += 1
        if _micro_outcome(m) == "confirmed":
            b["confirmed"] += 1
        elif _micro_outcome(m) == "corrected":
            b["corrected"] += 1
    for cat, b in by_category.items():
        res = b["confirmed"] + b["corrected"]
        b["accuracy_pct"] = round(100.0 * b["confirmed"] / res, 2) if res else None

    # A numeric string reads as its number and a row with no confidence as 0.0. A value that holds
    # no number is named in a flag and left out of every confidence-based count.
    confs = [_micro_confidence(m.get("confidence")) for m in micros]
    unreadable = [{"index": i, "claim": m.get("claim"), "confidence": m.get("confidence")}
                  for i, (m, c) in enumerate(zip(micros, confs))
                  if c is None and m.get("confidence") is not None]
    bad = {u["index"] for u in unreadable}
    confs = [c or 0.0 for c in confs]

    overconfident_misses = sum(
        1 for m, c in zip(micros, confs)
        if c >= 0.80 and _micro_outcome(m) == "corrected"
    )
    underconfident_hits = sum(
        1 for i, (m, c) in enumerate(zip(micros, confs))
        if i not in bad and c <= 0.40 and _micro_outcome(m) == "confirmed"
    )

    # Surprise + promotion
    surprises = []
    for idx, m in enumerate(micros):
        if idx in bad:
            continue
        conf = confs[idx]
        outcome = _micro_outcome(m) or None
        surprise = compute_surprise(outcome, conf)
        m["surprise"] = surprise

        promote_reason = None
        if surprise >= 7:
            promote_reason = "high_surprise"
        elif conf >= 0.90 and outcome == "corrected":
            promote_reason = "overconfident_violation"
        elif conf <= 0.30 and outcome == "confirmed":
            promote_reason = "underconfidence"
        if promote_reason:
            surprises.append({
                "index": idx,
                "claim": m.get("claim"),
                "confidence": conf,
                "outcome": outcome,
                "category": m.get("category"),
                "surprise": surprise,
                "promotion_reason": promote_reason,
                "encoding_score": min(1.0, 0.50 + surprise / 20.0),
            })

    # Step 6 actionable discoveries
    actionable = []
    promoted_by_cat = {}
    for s in surprises:
        promoted_by_cat[s["category"]] = promoted_by_cat.get(s["category"], 0) + 1
    for cat, n in promoted_by_cat.items():
        if n >= 3:
            actionable.append({
                "category": cat,
                "insight": f"Systematic surprises in {cat} — {n} high-surprise predictions",
                "suggested_work": f"Research {cat} domain deeper or review assumptions",
                "priority": "MEDIUM",
            })

    oc_by_cat = {}
    for m, c in zip(micros, confs):
        if c >= 0.80 and _micro_outcome(m) == "corrected":
            oc_by_cat[m.get("category", "uncategorized")] = (
                oc_by_cat.get(m.get("category", "uncategorized"), 0) + 1)
    for cat, n in oc_by_cat.items():
        if n >= 2:
            actionable.append({
                "category": cat,
                "insight": f"Overconfident failures in {cat} — mental model may be wrong",
                "suggested_work": f"Investigate {cat} assumptions and update knowledge",
                "priority": "HIGH",
            })

    flags = []
    if overconfident_misses > 0:
        flags.append("overconfident_misses")
    if underconfident_hits > 0:
        flags.append("underconfident_hits")
    if len(surprises) >= 3:
        flags.append("high_surprise_cluster")
    if actionable:
        flags.append("actionable_discoveries")
    if unrecognised:
        flags.append("unrecognised_outcomes")
    if unreadable:
        flags.append("unreadable_confidence")

    # : counted-once contract. Settled micros are counted into the
    # all-time counters at THIS pass and must then LEAVE the WM slot — the
    # caller writes micro_hypotheses_writeback back to WM, or --apply does it.
    # total_all_time is DERIVED (confirmed_all_time + corrected_all_time +
    # pending_now), never `+= total`: a carried pending micro re-batches every
    # pass, so the old increment counted it once per pass (observed 30 vs 9
    # resolved). The derived form counts each settled micro exactly once and
    # self-heals historical inflation on every write.
    # Only what was COUNTED leaves: pending micros stay, and so does any micro
    # whose outcome is neither settled nor pending (; flagged above).
    # : a VOIDED micro is counted into voided_all_time and leaves the
    # slot with the settled rows — it is NOT a score, so it is never in
    # pending_now and never in the accuracy denominator.
    pending_writeback = [m for m in micros
                         if _micro_outcome(m) not in COUNTED_OUTCOMES
                         and _micro_outcome(m) != VOIDED_OUTCOME]
    stats_delta = {
        "confirmed_delta": confirmed,
        "corrected_delta": corrected,
        "voided_delta": voided,
        "pending_now": unresolved,
        "rule": ("confirmed_all_time += confirmed_delta; corrected_all_time += "
                 "corrected_delta; voided_all_time += voided_delta; "
                 "total_all_time = confirmed_all_time + corrected_all_time + "
                 "pending_now (DERIVED, never += total; voided is not a score "
                 "and is not in total)"),
    }
    kept_note = (
        f"writeback {len(pending_writeback)} pending (settled + voided pruned)"
        if not unrecognised else
        f"writeback {len(pending_writeback)} kept = {unresolved} pending + "
        f"{unrecognised} unrecognised (settled + voided pruned)"
    )

    payload = {
        "subcommand": "batch-micro",
        "total": total,
        "confirmed": confirmed,
        "corrected": corrected,
        "voided": voided,
        "unresolved": unresolved,
        "unrecognised": unrecognised,
        "accuracy_pct": accuracy_pct,
        "by_category": by_category,
        "overconfident_misses": overconfident_misses,
        "underconfident_hits": underconfident_hits,
        "unreadable_confidence": unreadable,
        "promoted_to_encoding": len(surprises),
        "surprises": surprises,
        "actionable_discoveries": actionable,
        "stats_delta": stats_delta,
        "micro_hypotheses_writeback": pending_writeback,
        "flags": flags,
        "summary": (
            f"{total} micros: {confirmed} confirmed / {corrected} corrected "
            f"({accuracy_pct}%), promoted {len(surprises)}; {kept_note}"
        ),
    }
    if getattr(args, "enqueue", False):
        # Before the apply, which prunes the micros these items are made from: when an
        # append fails nothing is counted yet, and the re-run queues the rest and applies.
        # The detail names the way out of an append that is refused every time (rb-8935).
        try:
            payload["enqueue"] = _enqueue_surprises(surprises)
        except _ApplyError as exc:
            payload.update({"error": exc.code, "enqueue": exc.partial, "detail": exc.detail
                            + "; nothing is counted yet, so run the same command again. If the append keeps "
                              "failing, leave --enqueue out and queue the rest of surprises[] by hand"})
            if journal:
                payload["journal"] = "skipped (nothing is applied yet)"
            _emit(payload, 3)
            return
    if apply:
        # : voided rides the same counted-once path as settled — it is
        # counted into voided_all_time and pruned — but it is NOT a score, so it
        # never enters confirmed_all_time/corrected_all_time (see _next_micro_stats).
        settled = [(_micro_identity(m), _micro_outcome(m)) for m in micros
                   if _micro_outcome(m) in COUNTED_OUTCOMES
                   or _micro_outcome(m) == VOIDED_OUTCOME]
        try:
            payload["applied"] = _apply_batch_micro(payload, settled, cycle_id, init_stats)
        except _ApplyError as exc:
            payload.update({"error": exc.code, "detail": exc.detail, "applied": exc.partial})
            if journal:
                payload["journal"] = "skipped (the apply did not finish; " + (
                    "the counts landed: run it again, and if that run says skipped, write the block "
                    "by hand from this payload)" if exc.partial.get("stats") in ("written", "unchanged")
                    else "no block for counts not applied)")
            _emit(payload, 3)
            return
        if journal:
            # After the apply: the counts are durable now. Never changes the rc or "applied".
            try:
                payload["journal"] = _journal_batch(payload, cycle_id)
            except Exception as exc:  # noqa: BLE001
                payload["journal"] = f"failed ({type(exc).__name__}: {exc})"
    _emit(payload, 1 if flags else 0)


# -- --journal: the Step 5 journal block, written once the apply has landed

def _journal_body(payload):
    """The block's lines, laid out as outcome-batch-micro.md Step 5's template was."""
    resolved = payload["confirmed"] + payload["corrected"]
    pct = payload["accuracy_pct"]
    cats = sorted(payload["by_category"].items(), key=lambda kv: (-kv[1]["total"], str(kv[0])))
    lines = [
        f"Total: {payload['total']} | Confirmed: {payload['confirmed']}/{resolved} "
        + (f"({pct}%)" if pct is not None else "(none settled)"),
        f"Promoted to encoding: {payload['promoted_to_encoding']}",
        "Categories: " + ", ".join(f"{cat} {b['total']}" for cat, b in cats),
        "Notable surprises:" if payload["surprises"] else "Notable surprises: none",
    ]
    for s in payload["surprises"]:
        claim = " ".join(str(s.get("claim")).split())
        lines.append(f"- {claim} (confidence {s.get('confidence')}) → {s.get('outcome')}")
    if payload["overconfident_misses"]:
        lines.append(f"Self-model note: {payload['overconfident_misses']} high-confidence "
                     "micro-predictions were wrong")
    if payload["underconfident_hits"]:
        lines.append(f"Self-model note: {payload['underconfident_hits']} low-confidence "
                     "micro-predictions were right")
    return "\n".join(lines)


def _journal_batch(payload, cycle_id):
    """Append the block through journal-append.sh --block and read it back from the
    day file the wrapper names. Returns "ok (<file>)", "failed (<why>)" or
    "skipped (<why>)"; never raises, so the apply's result and rc stand either way."""
    ap = payload.get("applied") or {}
    if not ap.get("sessions_bumped") and not ap.get("already_counted") \
            and not any((ap.get("counted_now") or {}).values()):
        # A repeat pass of this cycle that counted nothing (the re-run after an rc 3 whose
        # counts and prune had landed): its numbers describe only the micros left in the slot.
        return f"skipped (a repeat pass of cycle {cycle_id} that counted nothing new)"
    title = f"Micro-Hypothesis Batch — {cycle_id}"
    body = _journal_body(payload)
    try:
        rc, out, err = _run_wrapper("journal-append.sh", "--block", title, "--body-file", "-", stdin=body)
    except _ApplyError as exc:
        return f"failed ({exc.detail})"
    said = " ".join(f"{err or ''} {out or ''}".split())[:200]
    if rc != 0:
        return f"failed (journal-append.sh rc={rc}: {said})"
    m = re.search(r"\bok: block=.* file=(\S*/journal/(\d{4})/(\d{2})/(\d{4}-\d{2}-\d{2})\.md)", out or "")
    if not m:   # exit 0 with no ok line: the wrapper skipped the write (a worker Body)
        return f"skipped ({said or 'journal-append.sh printed no ok line'})"
    try:
        day = Path(AGENT_DIR) / "journal" / m.group(2) / m.group(3) / (m.group(4) + ".md")
        landed = day.exists() and f"## {title}\n{body}" in day.read_text(encoding="utf-8")
    except (OSError, TypeError) as exc:
        return f"failed (block not read back from {m.group(1)}: {type(exc).__name__})"
    return f"ok ({m.group(1)})" if landed else f"failed (journal-append.sh said ok but the block is not in {m.group(1)})"


# -- --enqueue: the promoted surprises onto encoding_queue (Step 3's item)

def _queue_key(observation):
    """encoding-select.py's de-duplication key: whitespace-collapsed, lowercased."""
    return re.sub(r"\s+", " ", str(observation or "")).strip().lower()


def _category_node(category):
    """The tree node a category names (category-resolve.sh answer "node"), else None."""
    if not category:
        return None
    try:
        rc, out, _err = _run_wrapper("category-resolve.sh", "--label", str(category))
    except _ApplyError:
        return None
    if rc != 0:
        return None
    for line in out.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("answer") == "node":
            return row.get("tree_node") or None
        return None
    return None


def _enqueue_surprises(surprises):
    """Append each promoted surprise to encoding_queue, unless an item with the same
    observation is already queued. Raises _ApplyError (partial = what landed) when an
    append fails."""
    queued = {_queue_key(i.get("observation")) for i in _read_wm_slot("encoding_queue")
              if isinstance(i, dict)}
    done = {"enqueued": 0, "already_queued": 0, "items": []}
    nodes = {}
    for row in surprises:
        conf = row.get("confidence") or 0.0
        obs = f"MICRO: {row.get('claim')} — predicted {int(round(conf * 100))}% → {row.get('outcome')}"
        if _queue_key(obs) in queued:
            done["already_queued"] += 1
            continue
        cat = row.get("category")
        if cat not in nodes:
            nodes[cat] = _category_node(cat)
        item = {"observation": obs, "encoding_score": row.get("encoding_score"),
                "target_article": nodes[cat], "priority_class": "micro_surprise",
                "source_horizon": "micro", "timestamp": _now_iso()}
        rc, _out, err = _run_wrapper("wm-append.sh", "encoding_queue",
                                     stdin=json.dumps(item, ensure_ascii=False))
        if rc != 0:
            raise _ApplyError("enqueue_failed", f"wm-append.sh encoding_queue rc={rc}: {err.strip()[:160]}",
                              partial=done)
        queued.add(_queue_key(obs))
        done["enqueued"] += 1
        done["items"].append(obs)
    return done


# =============================================================================
# Batch micro --apply and micro-settle (, closes gap-248)
# =============================================================================
# Until  the caller carried batch-micro's stats_delta into pipeline
# meta by hand, edited last_session_stats, wrote the pending-only slot back and
# read both back (reflect-on-outcome Step 4). A skipped or half-done hand step
# left a counted micro in the slot to be counted twice (guard-5959). --apply is
# that procedure as one command; micro-settle is the settle step before it.
# Rationale (WHY the apply is ordered, fenced and tokened this way): core/config/rationale/batch-micro-apply.md

COUNTED_OUTCOMES = ("confirmed", "corrected")
SETTLE_VIA = "resolves_when:auto-settle"
# : a voided micro is an exit that is NOT a score. It leaves the
# pending set (so pending_now excludes it and accuracy stays confirmed over
# confirmed+corrected) and is counted separately, never in the denominator.
VOIDED_OUTCOME = "voided"
VOID_VIA = "micro-void"
# A resolver goal in one of these statuses is terminal-and-gone: the micro it
# names can never settle from it. "completed" is deliberately NOT here — a
# completed resolver's evidence may still be readable (occ146 datum rows 23/15).
_RESOLVER_GONE_STATUSES = frozenset({"skipped", "expired", "decomposed", "superseded"})
_GOAL_ID_RE = re.compile(r"\bg-\d+-\d+\b")
_CYCLE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
# voided_all_time is a grow-only counter () but is NOT validated in the
# same loop as the score counters: an older stats object predates the key and must
# not be refused, so a missing voided counter is read as 0 and grown from there.
_COUNTER_KEYS = ("confirmed_all_time", "corrected_all_time", "sessions_with_micros")
# A refusal of the INPUT (exit 2, nothing written). Every other _ApplyError is exit 3.
_SETTLE_INPUT_ERRORS = (
    "stdin_empty", "stdin_not_json", "stdin_not_a_list", "decision_malformed",
    "outcome_invalid", "evidence_required", "no_match", "ambiguous", "already_settled",
)
#  micro-void input refusals (exit 2, nothing written).
_VOID_INPUT_ERRORS = (
    "no_branch", "both_branches", "older_than_days_invalid", "no_candidates",
)


class _ApplyError(Exception):
    """A refusal, or a partial failure, of batch-micro --apply or micro-settle.

    partial says what had been written when it was raised, so the caller can
    tell a no-op re-run from a resume."""

    def __init__(self, code, detail, partial=None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.partial = partial if partial is not None else {}


def _apply_flags_refusal(apply, cycle_id, init_stats):
    """The refusal fields for a bad --apply flag combination, else None."""
    if apply:
        if not cycle_id or not _CYCLE_ID_RE.match(str(cycle_id)):
            return {
                "error": "cycle_id_required",
                "detail": ("--apply needs --cycle-id <id> of 1-80 characters from A-Z a-z 0-9 . _ : - ; "
                           "one id per reflect cycle, reused on a second pass of that cycle, is what "
                           "makes sessions_with_micros count the cycle once"),
            }
        return None
    if cycle_id is not None or init_stats:
        return {
            "error": "apply_flag_without_apply",
            "detail": ("--cycle-id and --init-stats act only together with --apply; "
                       "without it nothing is counted or written"),
        }
    return None


def _micro_identity(m):
    """What makes one slot entry THIS entry for the counted-once bookkeeping.

    The outcome is part of it: 7 of the 30 entries in a measured live slot shared
    a (claim, _item_ts) pair, so claim plus timestamp cannot tell a settled
    entry from its still-pending twin."""
    return "\x1f".join((str(m.get("claim")), str(m.get("_item_ts")), _micro_outcome(m)))


def _digest(identity):
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]


def _slot_starts_with(back, written):
    """True when the slot now begins with exactly the entries just written.

    A concurrent append lands AFTER them, so it is allowed; a dropped, reordered
    or re-valued entry is not."""
    if len(back) < len(written):
        return False
    return ([_micro_identity(b) for b in back[:len(written)]]
            == [_micro_identity(w) for w in written])


# -- store seams: every store this section touches is daemon-only, so it is reached
#    through its wrapper (no-python-cli-fallback.md). Tests replace these seams.

def _run_wrapper(name, *argv, stdin=None):
    """Run a core/scripts wrapper; return (rc, stdout, stderr)."""
    script = Path(PROJECT_ROOT) / "core" / "scripts" / name
    try:
        cp = subprocess.run(
            [BASH, script.as_posix(), *argv], input=stdin, capture_output=True,
            text=True, encoding="utf-8", timeout=180, cwd=str(PROJECT_ROOT))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _ApplyError("wrapper_failed", f"{name}: {type(exc).__name__}") from None
    return cp.returncode, cp.stdout, cp.stderr


def _apply_agent():
    name = os.environ.get("MIND_AGENT") or (Path(AGENT_DIR).name if AGENT_DIR else "")
    if not name:
        raise _ApplyError("agent_unknown", "no MIND_AGENT in the environment and no agent directory resolved")
    return name


def _read_pipeline_meta():
    rc, out, err = _run_wrapper("pipeline-read.sh", "--meta")
    if rc != 0:
        raise _ApplyError("meta_unreadable", f"pipeline-read.sh --meta rc={rc}: {err.strip()[:160]}")
    try:
        meta = json.loads(out)
    except ValueError:
        meta = None
    if not isinstance(meta, dict):
        raise _ApplyError("meta_unparsable", f"pipeline-read.sh --meta printed {len(out)} bytes that are not a JSON object")
    return meta


def _write_micro_stats(stats):
    """Replace micro_hypothesis_stats in pipeline meta (the daemon sets one flat key)."""
    # Default separators put spaces in the JSON, so list2cmdline quotes the argument. Git Bash on
    # Windows globs an unquoted argument from a native process: compact JSON arrived empty
    # ().
    rc, out, err = _run_wrapper(
        "pipeline-meta-update.sh", "micro_hypothesis_stats", json.dumps(stats))
    if rc != 0:
        raise _ApplyError("stats_write_failed", f"pipeline-meta-update.sh rc={rc}: {err.strip()[:160]}")


def _micro_slot_update_count():
    """The slot's write counter. Read it BEFORE the slot, so a write landing in
    between makes the later compare-and-set refuse instead of overwrite."""
    rc, out, err = _run_wrapper("wm-ages.sh", "--json")
    if rc != 0:
        raise _ApplyError("slot_token_unreadable", f"wm-ages.sh --json rc={rc}: {err.strip()[:160]}")
    try:
        count = json.loads(out)["micro_hypotheses"]["update_count"]
    except (ValueError, KeyError, TypeError):
        count = None
    if not isinstance(count, int) or isinstance(count, bool):
        raise _ApplyError("slot_token_unreadable", "wm-ages.sh --json carries no integer update_count for micro_hypotheses")
    return count


def _write_micro_slot(items, token):
    """Replace the slot with items only if its write counter is still token.

    Returns "ok", or "stale" when another writer got there first (nothing written)."""
    rc, out, err = _run_wrapper(
        "wm-set.sh", "micro_hypotheses", "--expect-update-count", str(token),
        stdin=json.dumps(items, separators=(",", ":"), default=str))
    if rc == 0:
        return "ok"
    if rc == 9:
        return "stale"
    raise _ApplyError("slot_write_failed", f"wm-set.sh micro_hypotheses rc={rc}: {err.strip()[:160]}")


# -- --apply

def _next_micro_stats(stats, payload, settled, agent, cycle_id, init_stats):
    """The next micro_hypothesis_stats object, built from the stored one. PURE.

    settled is [(identity, outcome)] for every settled micro now in the slot.
    Returns (new_stats, info). Raises _ApplyError, with nothing written, when the
    stored object cannot be built on: an absent count is not a zero count
    (guard-1641)."""
    if not isinstance(stats, dict):
        raise _ApplyError(
            "stats_key_absent",
            "pipeline meta has no micro_hypothesis_stats object; not starting the counters from zero")
    new = dict(stats)
    if not new:
        if not init_stats:
            raise _ApplyError(
                "stats_empty",
                "micro_hypothesis_stats is the empty object; if this is the world's first apply, "
                "re-run with --init-stats to start the counters at zero")
        new = {"confirmed_all_time": 0, "corrected_all_time": 0, "sessions_with_micros": 0}
    for key in _COUNTER_KEYS:
        v = new.get(key)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise _ApplyError(
                "stats_counter_unreadable",
                f"{key} is {v!r} in the stored stats; not repairing a counter by guessing")
    tokens = new.get("last_apply_by_agent")
    tokens = dict(tokens) if isinstance(tokens, dict) else {}
    mine = tokens.get(agent) if isinstance(tokens.get(agent), dict) else {}
    counted_before = mine.get("counted")
    seen = Counter(d for d in counted_before if isinstance(d, str)) if isinstance(counted_before, list) else Counter()
    # A micro whose digest this agent's last apply recorded was counted then: it is
    # still in the slot only because that apply's prune did not finish. Each recorded
    # digest excuses ONE entry, as the prune removes one entry per count.
    fresh = []
    for ident, outcome in settled:
        digest = _digest(ident)
        if seen[digest] > 0:
            seen[digest] -= 1
        else:
            fresh.append((ident, outcome))
    add_confirmed = sum(1 for _, o in fresh if o == "confirmed")
    add_corrected = sum(1 for _, o in fresh if o == "corrected")
    # : voided is a grow-only exit counter, never a score. A stats
    # object that predates the key is grown from 0, not refused (the empty init
    # below already seeds it, so only a pre-key object needs the default).
    v_cur = new.get("voided_all_time")
    if v_cur is None:
        v_cur = 0
    elif not isinstance(v_cur, int) or isinstance(v_cur, bool) or v_cur < 0:
        raise _ApplyError(
            "stats_counter_unreadable",
            f"voided_all_time is {v_cur!r} in the stored stats; not repairing a counter by guessing")
    add_voided = sum(1 for _, o in fresh if o == VOIDED_OUTCOME)
    confirmed_all = new["confirmed_all_time"] + add_confirmed
    corrected_all = new["corrected_all_time"] + add_corrected
    voided_all = v_cur + add_voided
    bump = mine.get("cycle_id") != cycle_id
    new["confirmed_all_time"] = confirmed_all
    new["corrected_all_time"] = corrected_all
    new["voided_all_time"] = voided_all
    new["total_all_time"] = confirmed_all + corrected_all + payload["stats_delta"]["pending_now"]
    if confirmed_all + corrected_all:
        # round(..., 3) is the precision merge_pipeline_meta recomputes at.
        new["accuracy_all_time"] = round(confirmed_all / (confirmed_all + corrected_all), 3)
    new["sessions_with_micros"] = new["sessions_with_micros"] + (1 if bump else 0)
    new["last_session_stats"] = {
        "date": _today(),
        "total": payload["total"],
        "confirmed": payload["confirmed"],
        "corrected": payload["corrected"],
        "voided": payload.get("voided", 0),
        "accuracy_pct": payload["accuracy_pct"],
        "promoted_to_encoding": payload["promoted_to_encoding"],
        "by_category": payload["by_category"],
    }
    # The idempotency token rides in the SAME whole-object write as the counters,
    # so "counted" and "recorded as counted" can never disagree.
    tokens[agent] = {"cycle_id": cycle_id, "counted": sorted(_digest(i) for i, _ in settled)}
    new["last_apply_by_agent"] = tokens
    return new, {
        "counted_now": {"confirmed": add_confirmed, "corrected": add_corrected,
                        "voided": add_voided},
        "already_counted": len(settled) - len(fresh),
        "sessions_bumped": bump,
    }


def _prune_counted(counted_ids, attempts=3):
    """Remove the counted micros from the slot, fenced on the slot's write counter.

    Re-reads the slot first, so a micro appended since batch-micro read it
    survives, and removes each counted identity at most as often as it was
    counted. The write is compare-and-set: when another writer got there first
    the whole read-compute-write repeats."""
    want = Counter(counted_ids)
    if not want:
        return {"before": None, "pruned": 0, "after": None, "verified": None}
    for _ in range(attempts):
        token = _micro_slot_update_count()
        items = _read_micro_hypotheses()
        left = Counter(want)
        kept = []
        for m in items:
            ident = _micro_identity(m)
            if left[ident] > 0:
                left[ident] -= 1
            else:
                kept.append(m)
        pruned = len(items) - len(kept)
        if pruned == 0:
            return {"before": len(items), "pruned": 0, "after": len(items), "verified": None}
        if _write_micro_slot(kept, token) == "stale":
            continue
        back = _read_micro_hypotheses()
        if not _slot_starts_with(back, kept):
            raise _ApplyError(
                "slot_readback_mismatch",
                f"the slot holds {len(back)} entries after writing {len(kept)}, and they are not the entries written")
        return {"before": len(items), "pruned": pruned, "after": len(back), "verified": True}
    raise _ApplyError(
        "slot_busy",
        f"the micro slot changed under {attempts} consecutive writes; the stats are already counted, "
        "so run the same command again")


def _apply_batch_micro(payload, settled, cycle_id, init_stats):
    """Count the settled micros into pipeline meta, then prune them from the slot.

    The order is the point (guard-5959): the counters and their idempotency token
    go in ONE whole-object write that is read back, and only then do the counted
    micros leave the slot. A failure after the stats write leaves them in the
    slot, and the same command run again counts nothing twice."""
    agent = _apply_agent()
    applied = {"cycle_id": cycle_id, "agent": agent, "stats": "unwritten", "slot": None}
    try:
        old = _read_pipeline_meta().get("micro_hypothesis_stats")
        new, info = _next_micro_stats(old, payload, settled, agent, cycle_id, init_stats)
        applied.update(info)
        if new != old:
            applied["stats"] = "write-attempted"
            _write_micro_stats(new)
            if _read_pipeline_meta().get("micro_hypothesis_stats") != new:
                raise _ApplyError(
                    "stats_readback_mismatch",
                    "the stored micro_hypothesis_stats differs from what was written; the slot was not pruned")
            applied["stats"] = "written"
        else:
            applied["stats"] = "unchanged"
        applied["stats_after"] = {k: new.get(k) for k in (
            "confirmed_all_time", "corrected_all_time", "voided_all_time",
            "total_all_time", "accuracy_all_time", "sessions_with_micros")}
        applied["slot"] = _prune_counted([i for i, _ in settled])
    except _ApplyError as exc:
        exc.partial = applied
        raise
    return applied


# -- micro-settle

def _parse_settle_input(raw):
    """[(claim_prefix, outcome, evidence)] from the stdin JSON, or an _ApplyError."""
    if not raw or not raw.strip():
        raise _ApplyError(
            "stdin_empty",
            "micro-settle reads a JSON list of {claim_prefix, outcome, evidence} on stdin and none was given")
    try:
        data = json.loads(raw)
    except ValueError:
        raise _ApplyError("stdin_not_json", "stdin is not valid JSON") from None
    if not isinstance(data, list) or not data:
        raise _ApplyError("stdin_not_a_list", "stdin must be a non-empty JSON list of {claim_prefix, outcome, evidence}")
    out = []
    for i, d in enumerate(data):
        if not isinstance(d, dict):
            raise _ApplyError("decision_malformed", f"entry {i} is not an object")
        prefix = d.get("claim_prefix")
        if not isinstance(prefix, str) or not prefix.strip():
            raise _ApplyError("decision_malformed", f"entry {i} has no claim_prefix")
        outcome = str(d.get("outcome") or "").strip().lower()
        if outcome not in COUNTED_OUTCOMES:
            raise _ApplyError("outcome_invalid", f"entry {i}: outcome must be confirmed or corrected (either case)")
        evidence = d.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            raise _ApplyError("evidence_required", f"entry {i}: evidence is required; a settlement with none is a guess")
        out.append((prefix, outcome, evidence.strip()))
    return out


def _settle_in_slot(decisions, attempts=3):
    """Apply the decisions to the slot in one compare-and-set write, then read it back."""
    for _ in range(attempts):
        token = _micro_slot_update_count()
        items = _read_micro_hypotheses()
        new_items = copy.deepcopy(items)
        now = _now_iso()
        settled = []
        for prefix, outcome, evidence in decisions:
            claims = [m for m in new_items if str(m.get("claim") or "").startswith(prefix)]
            hits = [m for m in claims if m.get("outcome") is None]
            if len(hits) > 1:
                raise _ApplyError(
                    "ambiguous",
                    f"claim_prefix {prefix!r} matches {len(hits)} unsettled micros; lengthen it until it matches one")
            if not hits:
                raise _ApplyError(
                    "already_settled" if claims else "no_match",
                    f"claim_prefix {prefix!r} matches no unsettled micro"
                    + (f" ({len(claims)} already carry an outcome)" if claims else ""))
            m = hits[0]
            m["outcome"] = outcome
            m["resolved_via"] = SETTLE_VIA
            m["resolved_at"] = now
            m["resolution_evidence"] = evidence
            entry = {"claim_prefix": prefix, "outcome": outcome}
            conf = _micro_confidence(m.get("confidence"))
            if conf is None and m.get("confidence") is not None:
                # no number to score against: the outcome is settled and the surprise left unset
                m["surprise"] = None
                entry["unreadable_confidence"] = m.get("confidence")
            else:
                m["surprise"] = compute_surprise(outcome, conf or 0.0)
            entry["surprise"] = m["surprise"]
            settled.append(entry)
        if _write_micro_slot(new_items, token) == "stale":
            continue
        back = _read_micro_hypotheses()
        if not _slot_starts_with(back, new_items):
            raise _ApplyError(
                "slot_readback_mismatch",
                f"the slot holds {len(back)} entries after writing {len(new_items)}, and they are not the entries written")
        return {
            "settled": settled,
            "slot_total": len(back),
            "pending_after": sum(1 for m in back if m.get("outcome") is None),
        }
    raise _ApplyError(
        "slot_busy",
        f"the micro slot changed under {attempts} consecutive writes; read it again before re-running")


def cmd_micro_settle(args):
    """Settle micros in the WM slot: on each micro a decision names, set the
    outcome, the surprise and the resolution fields; leave every other entry and
    every _item_ts as it was. Exit 2 = refused, nothing written; 3 = the write
    failed or could not be confirmed (read the slot before re-running)."""
    try:
        result = _settle_in_slot(_parse_settle_input(sys.stdin.read()))
    except _ApplyError as exc:
        rc = 2 if exc.code in _SETTLE_INPUT_ERRORS else 3
        _emit({"subcommand": "micro-settle", "error": exc.code, "detail": exc.detail, "settled": []}, rc)
        return
    _emit({
        "subcommand": "micro-settle",
        **result,
        "summary": (f"settled {len(result['settled'])} micro(s); the slot holds "
                    f"{result['slot_total']} ({result['pending_after']} pending), read back"),
    }, 0)


# =============================================================================
# micro-void — an exit that is not a score ()
# =============================================================================
# The slot's bound (measured for this goal): cap 30 with pure FIFO eviction by
# _item_ts, and item-stale pruning that touches ONLY settled micros — so an
# unsettled micro whose resolves_when names a goal that is gone or
# terminal-and-gone sits in the pending set forever, and accuracy keeps
# describing only the micros that were cheap to settle (survivorship).
# micro-void gives such a micro a recorded exit: outcome "voided", a
# void_reason naming WHY, and it leaves the pending set with the counted rows
# at the next batch-micro --apply. A void is never a score: it never enters
# confirmed/corrected, so accuracy_all_time is unchanged by it.

def _goal_status(goal_id):
    """(rc, status_or_None) for one goal id, via the daemon wrapper.

    rc 0 + a status string: the goal reads that status. An evicted goal comes back as a census row
    that holds terminal_status and no status key, so that is read (g-378-19601: an evicted
    completed goal read as gone).
    rc 0 + None: no row at all, or a row with neither field — the goal is GONE.
    rc != 0: UNKNOWN — the caller must treat it as unresolvable and skip.
    """
    rc, out, _err = _run_wrapper(
        "aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    if rc != 0:
        return rc, None
    try:
        rows = json.loads(out)
    except ValueError:
        return 3, None
    if not isinstance(rows, list) or not rows:
        return 0, None
    status = rows[0].get("status") or rows[0].get("terminal_status")
    return 0, (str(status) if status else None)


def _resolver_ids(m):
    """Distinct goal ids of a micro's resolvers: [] unless resolves_when names a goal.

    The consumer is what uses the verdict, not what produces the signal, so a goal named only
    there is no resolver (g-378-19601). When resolves_when names a goal, the consumer's ids still
    count, so a live consumer goal keeps the micro pending.
    """
    when = str(m.get("resolves_when") or "")
    if not _GOAL_ID_RE.search(when):
        return []
    return sorted(set(_GOAL_ID_RE.findall(f"{when} {m.get('consumer') or ''}")))


def _void_candidates(items, older_than_days=None, resolvers_gone=False):
    """(candidates, skipped) — PURE apart from the _goal_status seam.

    candidates: [(index, micro, reason)] for every unsettled micro a branch
    says to void. skipped: [(index, micro, why_not)] for the unsettled ones a
    branch considered but kept (unreadable query, live resolver, no ids, no
    timestamp). The caller decides what to do with them; nothing is written.
    """
    candidates = []
    skipped = []
    now = datetime.now()
    for i, m in enumerate(items):
        if not isinstance(m, dict) or m.get("outcome") is not None:
            continue
        if older_than_days is not None:
            ts = m.get("_item_ts")
            if not ts:
                skipped.append((i, m, "no _item_ts; cannot age"))
                continue
            try:
                dt = datetime.fromisoformat(str(ts))
            except (ValueError, TypeError):
                skipped.append((i, m, f"_item_ts {ts!r} unreadable"))
                continue
            age_days = (now - dt).total_seconds() / 86400.0
            if age_days > older_than_days:
                candidates.append((i, m, f"age: unresolved >{older_than_days} d at void time"))
            else:
                skipped.append((i, m, f"age {age_days:.1f} d <= {older_than_days}"))
        if resolvers_gone:
            ids = _resolver_ids(m)
            if not ids:
                if older_than_days is None:
                    skipped.append((i, m, "resolves_when names no goal id"))
                continue
            gone = []
            live = []
            unknown = False
            for gid in ids:
                rc, status = _goal_status(gid)
                if rc != 0:
                    unknown = True
                    break
                # status None = the goal row is GONE (evicted from the live
                # store). That is the strongest "gone" there is, so it joins
                # the terminal-and-gone set, not the live one.
                if status is None or status in _RESOLVER_GONE_STATUSES:
                    gone.append(f"{gid}={status if status else 'gone'}")
                else:
                    live.append(f"{gid}={status}")
            if unknown:
                if older_than_days is None:
                    skipped.append((i, m, "a resolver query was unreadable; kept"))
                continue
            if gone and not live:
                candidates.append((i, m, "resolvers gone: " + ", ".join(gone)))
            elif older_than_days is None:
                skipped.append((i, m, "names a live or completed resolver"))
    return candidates, skipped


def _void_in_slot(candidates, attempts=3, dry_run=False):
    """Stamp outcome/void fields on the candidates in ONE compare-and-set write.

    Same CAS + readback discipline as _settle_in_slot. With dry_run the slot is
    untouched and the stamped copy is reported for review only."""
    if dry_run:
        preview = copy.deepcopy(items_for_preview(candidates))
        return {"voided": preview, "slot_total": None, "pending_after": None,
                "written": False}
    want = {_micro_identity(m) for _i, m, _r in candidates}
    reasons = {_micro_identity(m): r for _i, m, r in candidates}
    for _ in range(attempts):
        token = _micro_slot_update_count()
        items = _read_micro_hypotheses()
        new_items = copy.deepcopy(items)
        now = _now_iso()
        voided = []
        for m in new_items:
            ident = _micro_identity(m)
            if ident in want and m.get("outcome") is None:
                m["outcome"] = VOIDED_OUTCOME
                m["voided_via"] = VOID_VIA
                m["voided_at"] = now
                m["void_reason"] = reasons.get(ident, "unspecified")
                voided.append({"claim": str(m.get("claim"))[:80],
                               "reason": m["void_reason"]})
        if not voided:
            return {"voided": [], "slot_total": len(new_items),
                    "pending_after": sum(1 for m in new_items if m.get("outcome") is None),
                    "written": False}
        if _write_micro_slot(new_items, token) == "stale":
            continue
        back = _read_micro_hypotheses()
        if not _slot_starts_with(back, new_items):
            raise _ApplyError(
                "slot_readback_mismatch",
                f"the slot holds {len(back)} entries after writing {len(new_items)}, and they are not the entries written")
        return {"voided": voided, "slot_total": len(back),
                "pending_after": sum(1 for m in back if m.get("outcome") is None),
                "written": True}
    raise _ApplyError(
        "slot_busy",
        f"the micro slot changed under {attempts} consecutive writes; read it again before re-running")


def items_for_preview(candidates):
    """The stamped copy a dry-run reports (nothing written)."""
    now = _now_iso()
    preview = []
    for _i, m, reason in candidates:
        row = copy.deepcopy(m)
        row["outcome"] = VOIDED_OUTCOME
        row["voided_via"] = VOID_VIA
        row["voided_at"] = now
        row["void_reason"] = reason
        preview.append(row)
    return preview


def cmd_micro_void(args):
    """Give an unsettled micro an exit that is not a score ().

    Exactly one branch per call: --older-than-days N (age) or --resolvers-gone
    (every named resolver goal is gone or terminal-and-gone). --dry-run
    computes and reports, writes nothing. Exit 2 = refused input, nothing
    written; 3 = write not confirmed (read the slot before re-running)."""
    older = getattr(args, "older_than_days", None)
    resolvers_gone = bool(getattr(args, "resolvers_gone", False))
    dry_run = bool(getattr(args, "dry_run", False))
    if older is not None and resolvers_gone:
        _emit({"subcommand": "micro-void", "error": "both_branches",
               "detail": "give exactly ONE branch: --older-than-days N or --resolvers-gone"}, 2)
        return
    if older is not None:
        try:
            older = int(older)
        except (TypeError, ValueError):
            _emit({"subcommand": "micro-void", "error": "older_than_days_invalid",
                   "detail": f"--older-than-days {older!r} is not an integer"}, 2)
            return
        if older < 1:
            _emit({"subcommand": "micro-void", "error": "older_than_days_invalid",
                   "detail": f"--older-than-days must be >= 1, got {older}"}, 2)
            return
    if older is None and not resolvers_gone:
        _emit({"subcommand": "micro-void", "error": "no_branch",
               "detail": "give one branch: --older-than-days N or --resolvers-gone"}, 2)
        return
    try:
        items = _read_micro_hypotheses()
        candidates, skipped = _void_candidates(
            items, older_than_days=older, resolvers_gone=resolvers_gone)
        if not candidates:
            _emit({"subcommand": "micro-void", "error": "no_candidates",
                   "detail": "no unsettled micro qualifies for this branch",
                   "considered": len([1 for m in items
                                      if isinstance(m, dict) and m.get("outcome") is None]),
                   "skipped": [{"claim": str(m.get("claim"))[:60], "why": why}
                               for _i, m, why in skipped]}, 2)
            return
        result = _void_in_slot(candidates, dry_run=dry_run)
    except _ApplyError as exc:
        _emit({"subcommand": "micro-void", "error": exc.code, "detail": exc.detail}, 3)
        return
    branch = (f"age >{older} d" if older is not None else "resolvers gone")
    _emit({
        "subcommand": "micro-void",
        "branch": branch,
        "dry_run": dry_run,
        **result,
        "summary": (f"{'would void' if dry_run else 'voided'} {len(result['voided'])} "
                    f"micro(s) via {branch}"
                    + (f"; slot holds {result['slot_total']} "
                       f"({result['pending_after']} pending), read back"
                       if not dry_run else "")),
    }, 0)


# =============================================================================
# run-all — cascade encoding-score → dual-classification
# =============================================================================

def cmd_run_all(args):
    """Stub: callers usually want one subcommand at a time. run-all exists for
    symmetry but just documents what the caller should invoke."""
    _emit({
        "subcommand": "run-all",
        "note": "reflect-bookkeeping subcommands are per-hypothesis; call them individually",
        "recommended_cascade": [
            "encoding-score  (Step 2.7)",
            "dual-classification  (Step 7.6c)",
            "context-gap  (Step 7.7)",
            "utilization-delta  (Step 7.7f)",
        ],
        "summary": "no-op meta-subcommand",
    }, 0)


# =============================================================================
# Dispatch
# =============================================================================

DISPATCH = {
    "encoding-score": cmd_encoding_score,
    "dual-classification": cmd_dual_classification,
    "convention-routing": cmd_convention_routing,
    "entity-normalize": cmd_entity_normalize,
    "context-gap": cmd_context_gap,
    "utilization-delta": cmd_utilization_delta,
    "experience-usefulness": cmd_experience_usefulness,
    "surprise-recalibrate": cmd_surprise_recalibrate,
    "batch-micro": cmd_batch_micro,
    "micro-settle": cmd_micro_settle,
    "micro-void": cmd_micro_void,
    "surprise": cmd_surprise,
    "run-all": cmd_run_all,
}


def main():
    p = argparse.ArgumentParser(description="Reflect bookkeeping (Tier 1a)")
    p.add_argument("subcommand", choices=list(DISPATCH.keys()))

    # encoding-score inputs
    p.add_argument("--novelty", type=float, default=0.5)
    p.add_argument("--outcome-impact", type=float, default=0.5)
    p.add_argument("--surprise", type=float, default=0.0)
    p.add_argument("--goal-relevance", type=float, default=0.5)
    # default None, not 0: an explicit --repetition-count must win over
    # --violation-cause's count; cmd_encoding_score reads None as 0.
    p.add_argument("--repetition-count", type=int, default=None)
    p.add_argument("--domain-class", type=str, default=None)
    p.add_argument("--precision-items", type=int, default=0)
    p.add_argument("--violation-cause", type=str, default=None)
    p.add_argument("--domain-class-of", type=str, default=None)

    # dual-classification inputs
    p.add_argument("--outcome", type=str, default=None)
    # default=None is a SENTINEL, not an absent default: `surprise` must
    # distinguish "caller omitted this" from "caller passed 0.5", and reading
    # argparse's parsed value is the only reliable way to tell (an argv scan
    # misses the `--confidence=0.5` equals form). Consumers that want the old
    # 0.5 default apply it themselves -- see cmd_dual_classification.
    p.add_argument("--confidence", type=float, default=None)

    # convention-routing inputs
    p.add_argument("--lesson", type=str, default=None)
    # --recurrence-count MUST be the LLM's semantic-similarity count over
    # active guardrails (guardrails-read.sh --active, then judge which match
    # the lesson's MEANING — not substring). The script does NOT re-derive
    # this; default=0 is a conservative floor that under-fires promotion, not
    # a valid answer. Callers that skip the semantic check degrade this
    # subcommand silently. See reflect-on-outcome Step 2.5b.
    p.add_argument("--recurrence-count", type=int, default=0)

    # entity-normalize inputs
    p.add_argument("--entities", type=str, default=None)

    # context-gap inputs
    p.add_argument("--hypothesis-category", type=str, default="uncategorized")
    p.add_argument("--consulted-nodes", type=str, default="[]")
    p.add_argument("--consulted-signatures", type=str, default="[]")

    # utilization-delta inputs
    p.add_argument("--deliberation", type=str, default=None)

    # batch-micro --apply inputs ()
    p.add_argument("--apply", action="store_true")
    p.add_argument("--cycle-id", type=str, default=None)
    p.add_argument("--init-stats", action="store_true")
    p.add_argument("--enqueue", action="store_true")
    p.add_argument("--journal", action="store_true")

    # experience-usefulness input (replay Step 4)
    p.add_argument("--retrieved", action="store_true")

    # micro-void inputs ()
    p.add_argument("--older-than-days", type=int, default=None)
    p.add_argument("--resolvers-gone", action="store_true")
    p.add_argument("--dry-run", action="store_true")

    args = p.parse_args()
    log_script_decision("reflect-bookkeeping", {"subcommand": args.subcommand})
    DISPATCH[args.subcommand](args)


if __name__ == "__main__":
    main()
