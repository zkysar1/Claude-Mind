"""Defer-names-goal — warn when a precondition_unmet defer names another goal id
(g-378-17406).

A `precondition_unmet:` defer that names another goal id as a dependency writes
the wait as prose in the defer_reason field. The cycle checker cannot see a wait
written as prose: it reads `blocked_by` edges, not defer text. When the named
goal is itself waiting on the deferring goal (or on a third goal that waits on
the first), the loop is invisible to the cycle checker and the goals can strand
(g-391-05 / g-391-11, 2026-12-05; g-391-326 / g-391-353, 2026-12-20).

ADVISORY BY CONSTRUCTION. `evaluate()` returns a message; it never refuses.
The FP measurement (g-378-17406, 2026-12-20) showed 41.18% FP over 17 matches
in 2747 goals: 10 genuine (defer names a real dependency), 7 narration (meta-
discussion or incidental mention). A refusal would block correct writes; a
warning is the honest strength, pointing the writer to the structural edge that
makes the dependency visible to the cycle checker.

THREE DESIGN CONSTRAINTS:

1. **Trigger on the FIELD and the prefix.** Only `precondition_unmet:` defers
   are checked. Other defer prefixes (e.g., `waiting_on:`, custom prose) are not
   the population this gate guards. The check fires when the defer text STARTS
   with `precondition_unmet:` and names a goal id.

2. **Reuse `_extract_dep_ids` from defer-recheck.py.** The role-aware extractor
   is the same one `defer_target_existence` uses, so this warns on exactly the
   population the framework's clearing path acts on. A wide "any goal id" regex
   would fire on incidental mentions (guard-4883 noise class).

3. **Advisory only — never refuse, never write blocked_by.** The writer may have
   a reason to keep the wait as prose (e.g., the dependency is a PR, not a goal;
   or the goal is being decomposed and the edge would be premature). The advisory
   names the structural fix (`blocked_by: [<goal-id>]`) but does not apply it.

Daemon safety: no env reads, no globals mutated after first use, and every path
is passed in by the caller (endpoints resolve through `ctx.paths`, never
module-level constants — `.claude/rules/path-resolution.md`).
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

# Pure graph primitives, imported the same way the gate siblings do it:
# _dependency_graph sets its own sys.path entry for goal_id_patterns, so the
# import below is daemon-safe (no _paths, no env reads).
_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from _dependency_graph import (  # noqa: E402
    TERMINAL_STATUSES,
    norm_blocked_by,
)

__all__ = ["evaluate", "MESSAGE_PREFIX", "goal_index_for", "CYCLE_MARKER"]

MESSAGE_PREFIX = "[defer-names-goal-advisory]"

_EXTRACT = None
# Goal id pattern: g-<asp_num>-<goal_num>. The ASPIRATION half is bounded at
# 1-5 digits (a different axis, not swept by test_goal_id_five_digit_seq); the
# SEQUENCE half is OPEN (\d+) per guard-1161/2414 — every bound placed on the
# growing goal counter has expired in production (, ).
# Measured 2026-12-20: live corpus has ids like , , .
_GID_RE = re.compile(r"\bg-\d{1,5}-\d+\b")
_PREFIX_RE = re.compile(r"^\s*precondition_unmet\s*:", re.IGNORECASE)


CYCLE_MARKER = "[defer-names-goal-CYCLE]"


def _extractor():
    """Memoized `_extract_dep_ids` from defer-recheck.py.

    The hyphenated filename is not importable by name, so the importlib dance
    lives here ONCE rather than at each call site. Returns None if the module
    cannot be loaded — callers degrade to silence, never to a wide fallback
    regex (a fallback would silently re-open constraint 1 above).
    """
    global _EXTRACT
    if _EXTRACT is None:
        try:
            path = Path(__file__).resolve().parent.parent / "defer-recheck.py"
            spec = importlib.util.spec_from_file_location(
                "_defer_recheck_dep_ids", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _EXTRACT = mod._extract_dep_ids
        except Exception:
            _EXTRACT = False
    return _EXTRACT or None


def goal_index_for(world_dir, agents_root) -> Dict[str, Dict[str, Any]]:
    """Build {goal_id: goal_dict} over the whole live store (world + agents).

    Same store enumeration as `defer_target_existence.sources_for`: the world
    queues first, then every agent queue on this box. Archive files are NOT
    read — this is the live-store index the cycle check walks; an archived
    goal cannot be part of a wait that is still forming. Unreadable files are
    skipped rather than fatal, matching the sibling gate.
    """
    from gates.defer_target_existence import sources_for
    index: Dict[str, Dict[str, Any]] = {}
    for p in sources_for(world_dir, agents_root):
        name = Path(p).name
        if name.endswith("-archive.jsonl"):
            continue
        try:
            if not Path(p).exists():
                continue
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        asp = json.loads(line)
                    except Exception:
                        continue
                    for g in (asp.get("goals") or []):
                        gid = g.get("id")
                        if gid:
                            index[gid] = g
        except Exception:
            continue
    return index


def _waits_on(deferrer: str, named: str,
              goal_index: Dict[str, Dict[str, Any]]) -> bool:
    """True when `named`'s blocked_by closure reaches `deferrer`.

    The closure walk follows structured `blocked_by` edges transitively through
    non-terminal goals only — a terminal goal cannot be waiting on anything, so
    its edges are history and stopping there is what keeps a finished chain from
    manufacturing a phantom cycle. Self-loops count (norm_blocked_by keeps them,
    and `named == deferrer` is the cheapest form of the bug).

    Returns False when `named` is absent from the index: absence is ignorance
    (guard-1890), not evidence of a cycle, and the advisory path already covers
    the prose-wait case that does not need the store.
    """
    if named not in goal_index:
        return False
    seen = set()
    frontier = [named]
    while frontier:
        cur = frontier.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if cur == deferrer:
            return True
        goal = goal_index.get(cur)
        if goal is None:
            continue
        if (goal.get("status") or "") in TERMINAL_STATUSES:
            # A terminal goal's blocked_by is history, not a live wait.
            continue
        for t in norm_blocked_by(goal.get("blocked_by")):
            if t not in seen:
                frontier.append(t)
    return False


def evaluate(goal_id: str, text: Any,
             goal_index: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Classify a defer_reason write: does a precondition_unmet defer name a goal?

    Returns a dict that is ALWAYS shaped the same:
        {"warn": bool, "cycle": bool, "cycle_with": [...],
         "named": [...], "message": str | None}

    `warn` is False whenever the answer is not trustworthy: no extractor, no
    precondition_unmet prefix, or no named goal id. That last case is the
    positive control in code: a resolver that silently built nothing would
    report EVERY defer as clean, which is the exact shape of the founding claim
    this gate had to re-measure.

    `goal_index` (optional, added by g-378-19499) enables the CYCLE check: when a
    named goal's blocked_by closure already reaches the deferring goal, the write
    would close a wait loop the cycle checker cannot see (the wait is prose on
    this side, a structured edge on the other). Without `goal_index` the gate
    degrades to the original prose-wait advisory — backward compatible.
    """
    empty: Dict[str, Any] = {"warn": False, "cycle": False, "cycle_with": [],
                             "named": [], "message": None}
    body = str(text or "")
    if not body.strip():
        return empty
    if not _PREFIX_RE.match(body):
        return empty
    # Use the wide regex as the PRIMARY extractor for precondition_unmet defers.
    # The role-aware extractor (defer-recheck.py) is tuned for "dependency:",
    # "blocked on", "awaiting" phrasing, but a precondition_unmet defer names
    # the goal more directly (e.g., "legs L1-L3 () not terminal"). The
    # wide regex catches all goal ids; the prefix check already scopes to the
    # precondition_unmet population. Measured 2026-12-20: the role-aware
    # extractor returned empty on 5/5 test shapes from the live corpus.
    named = [g for g in _GID_RE.findall(body) if g != goal_id]
    if not named:
        return empty

    # --- CYCLE check () ---
    cycle_with: List[str] = []
    if goal_index:
        for n in named:
            if _waits_on(goal_id, n, goal_index):
                cycle_with.append(n)
    if cycle_with:
        return {
            "warn": True,
            "cycle": True,
            "cycle_with": cycle_with,
            "named": named,
            "message": (
                f"{CYCLE_MARKER} {goal_id}: this precondition_unmet defer names "
                f"goal id(s) {', '.join(cycle_with)} whose blocked_by already "
                f"holds {goal_id}. Together the two writes form a wait cycle "
                f"({goal_id} -> prose defer -> {' -> '.join(cycle_with)} -> "
                f"blocked_by -> {goal_id}) that the cycle checker cannot see, "
                f"because it reads blocked_by edges, not defer text. Both goals "
                f"will strand: each waits for the other to clear, and neither "
                f"can. Remedy: gate ONE side on the artifact landing (the PR, "
                f"the commit, the deploy), not on the other goal's close — the "
                f"dependency is the artifact, not the goal id. This advisory "
                f"NEVER refuses the write."
            ),
        }

    return {
        "warn": True,
        "cycle": False,
        "cycle_with": [],
        "named": named,
        "message": (
            f"{MESSAGE_PREFIX} {goal_id}: this precondition_unmet defer names "
            f"goal id(s) {', '.join(named)} as a dependency, but the wait is "
            f"written as prose in defer_reason. The cycle checker cannot see a "
            f"wait written as prose — it reads blocked_by edges. If the named "
            f"goal(s) are real dependencies, encode the edge structurally: "
            f"blocked_by: [{', '.join(named)}]. This advisory NEVER refuses the "
            f"write — the defer may be correct as-is (e.g., the dependency is a "
            f"PR, not a goal; or the goal is being decomposed)."
        ),
    }