"""_tree_growth_bound -- the tree-growth gate's rule, for a script that writes a node itself.

tree-growth-gate.py refuses an Edit-tool write that grows a knowledge-tree node near
its Read cap. A script that writes a node body directly is not a tool call, so no
hook sees it: decision-rules-append.py (Phase 8e, every deep goal) appended rules
past the gate this way. Such a script asks here before it writes. The gate stays
the one definition of the bound: its own decide() and deny_reason() run, never a
copy (rb-2932).

Callers: decision-rules-append.py refuses the append; tree-add-child-node.py skips
the parent's pointer. decision-rules-increment.py is deliberately not a caller: it
adds a counter to a rule already in the node (about 28 bytes, once per rule), and a
refused counter would leave a used rule reading `applied: 0`, the predicate
reflect-maintain Step 2.55 retires rules on.

Callers also include knowledge-edit-apply.py (a member edit REPLACES the body, so a
refused edit exits 1 and the node stays byte-identical; g-115-13104).

Exempt, each with its reason (g-115-13104; the census found these as the remaining
direct writers of node bodies):
- tree-inbound-ref-fix.py repoints backticked paths after a reparent. The growth per
  node is the path-length difference times the refs it holds, tens of bytes, and a
  refusal would strand the very dangling cross-reference the tool exists to repair
  (validate flags that as a warning, which is the worse state).
- coordination_merge.py unions sections of a node two boxes both changed. A merge
  cannot refuse without losing one side's data, so it has no bound; an over-cap
  result is DETECTED, not prevented: tree.py's distill-candidate sweep flags a node
  past the Read cap (crit3, oversized-append-grown) and the verbatim carve recipe
  splits it.
- decision-rule-promote.py adds a `[promoted: <id>]` marker to a rule (about 24 bytes,
  once per rule) after its guardrail is written. A refused marker would leave the rule
  unmarked, and every later curate-memory pass would add the guardrail again.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_GATE = Path(__file__).resolve().parent / "tree-growth-gate.py"
_gate = None


def _load():
    global _gate
    if _gate is None:
        spec = importlib.util.spec_from_file_location("tree_growth_gate", _GATE)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except SystemExit:  # the gate exits 0 when its helpers will not import
            raise RuntimeError("tree-growth-gate.py did not load") from None
        _gate = mod
    return _gate


def check(path, new_text):
    """None when writing `new_text` (LF) over the node at `path` is within the bound,
    else (rule, reason): the rule the gate refuses it under, and the gate's own
    refusal text. A file outside knowledge/tree is never bounded. Raises when the
    gate cannot load or decide; the caller chooses what that means."""
    gate = _load()
    if not gate.in_scope(str(path)):
        return None
    verdict = gate.decide(str(path), "Write", {"content": new_text})
    if verdict is None:
        return None
    try:
        reason = gate.deny_reason(verdict)
    except Exception:  # noqa: BLE001 - the gate's own fallback (guard-3803)
        reason = gate._FALLBACK_REASON
    return verdict["rule"], reason
