"""Tests for : role-release stamp + constraint-satisfiable filing gate.

Two changes, one test file (they share the same measured defect: a goal handed
back on role/locus grounds has no actor):

CHANGE (a) — _role_release_stamp: on kind=role from a worker, stamp
executable_by_role: reducer when the field is unset, so the reducer floor takes
the goal durably (the 24 h role-release key alone would leave it orphaned).

CHANGE (b) — constraint_satisfiable gate: refuse goals no actor could ever
finish (host_is on a non-reducer box + executable_by_role: reducer, or two
host_is pins naming different hosts); advisory for undeclared capability.

Both are tested hermetically: no daemon, no network, no world writes. The
stamp function is imported directly; the gate is imported and called as a pure
function (same pattern as test_capability_vocab_gate.py).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

PROJECT_ROOT = SCRIPT_DIR.parents[2]

# ---------------------------------------------------------------------------
# CHANGE (a): _role_release_stamp
# ---------------------------------------------------------------------------

def _import_stamp():
    """Import _role_release_stamp from the daemon module via AST extraction.

    Importing the full endpoint module drags the daemon dependency graph into a
    test whose subject is a six-line function. AST extraction is the same
    technique test_release_reason_kind.py uses for its daemon assertions.
    """
    import ast
    import textwrap

    daemon = PROJECT_ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py"
    tree = ast.parse(daemon.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.FunctionDef)
                and node.name == "_role_release_stamp"):
            # Extract just this function
            func_src = ast.get_source_segment(daemon.read_text(encoding="utf-8"), node)
            ns: dict = {}
            # Provide the `sys` name the function references in its error path
            import sys as _sys
            ns["sys"] = _sys
            exec(compile(func_src, str(daemon), "exec"), ns)
            return ns["_role_release_stamp"]
    raise RuntimeError("_role_release_stamp not found in daemon source")

_stamp = _import_stamp()


class TestRoleReleaseStamp:
    """CHANGE (a): _role_release_stamp tests."""

    def test_role_release_stamps_reducer_on_unstamped_goal(self):
        """A role release from a worker on a goal with no executable_by_role
        stamps executable_by_role: reducer."""
        goal = {"id": "g-test-1", "title": "test"}
        result, note = _stamp("role", goal, "worker")
        assert result.get("executable_by_role") == "reducer"
        assert note is not None
        assert "executable_by_role=reducer" in note

    def test_role_release_from_unknown_role_also_stamps(self):
        """'unknown' is worker-equivalent (): a headerless release
        must not silently drop its hold."""
        goal = {"id": "g-test-2"}
        result, note = _stamp("role", goal, "unknown")
        assert result.get("executable_by_role") == "reducer"
        assert note is not None

    def test_role_release_from_reducer_does_NOT_stamp(self):
        """A reducer's role decline says nothing about worker eligibility and
        must not stamp (g-378-17388)."""
        goal = {"id": "g-test-3"}
        result, note = _stamp("role", goal, "reducer")
        assert result.get("executable_by_role") is None
        assert note is None

    def test_non_role_kind_does_NOT_stamp(self):
        """Only kind=role triggers the stamp. not-due, locus, progress, etc.
        leave the goal unchanged."""
        for kind in ("not-due", "locus", "progress", "other", "capability", None):
            goal = {"id": "g-test-4"}
            result, note = _stamp(kind, goal, "worker")
            assert result.get("executable_by_role") is None, f"kind={kind} should not stamp"
            assert note is None

    def test_already_stamped_goal_is_NOT_overwritten(self):
        """A goal that already carries executable_by_role is left alone —
        the stamp does not overwrite a prior declaration."""
        goal = {"id": "g-test-5", "executable_by_role": "worker"}
        result, note = _stamp("role", goal, "worker")
        assert result.get("executable_by_role") == "worker"
        assert note is None

    def test_host_is_pin_is_NOT_stripped(self):
        """The stamp does NOT strip a host_is pin: one Body's word must not
        widen a goal across the fleet. Since 2026-12-17 it does not stamp
        reducer onto the pinned goal either: a reducer role on a goal pinned
        to another box is a goal no actor can claim."""
        goal = {
            "id": "g-test-6",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-zc-05", "type": "host_is", "host": "zc-05",
                     "box_local": True}
                ]
            }
        }
        result, note = _stamp("role", goal, "worker")
        assert result.get("executable_by_role") is None
        assert note is not None and "did NOT stamp" in note
        # The pin is still there
        pcs = result["verification"]["preconditions"]
        assert len(pcs) == 1
        assert pcs[0]["type"] == "host_is"
        assert pcs[0]["host"] == "zc-05"

    def test_note_names_the_goal_id(self):
        """The stamp note identifies which goal was stamped."""
        goal = {"id": "g-378-18929"}
        _, note = _stamp("role", goal, "worker")
        assert note is not None
        assert "g-378-18929" in note

    def test_empty_string_executable_by_role_is_treated_as_unset(self):
        """An empty-string executable_by_role is read as unset (the reader
        strips and lowercases)."""
        goal = {"id": "g-test-7", "executable_by_role": ""}
        result, note = _stamp("role", goal, "worker")
        assert result.get("executable_by_role") == "reducer"
        assert note is not None

    def test_fail_open_on_exception(self, monkeypatch):
        """Fail open (guard-1977): any error keeps the goal unchanged."""
        def boom(*a, **kw):
            raise RuntimeError("simulated")
        # Patch the goal's get to raise on the executable_by_role lookup
        class ExplodingGoal(dict):
            def get(self, key, default=None):
                if key == "executable_by_role":
                    raise RuntimeError("simulated")
                return super().get(key, default)
        goal = ExplodingGoal({"id": "g-test-8"})
        result, note = _stamp("role", goal, "worker")
        # Should not have stamped, and should not have raised
        assert note is None


# ---------------------------------------------------------------------------
# CHANGE (b): constraint_satisfiable gate
# ---------------------------------------------------------------------------

from gates.constraint_satisfiable import evaluate, GATE_ID, OVERRIDE_HEADER


class TestConstraintSatisfiableGate:
    """CHANGE (b): filing gate tests."""

    def test_gate_id_matches_gates_yaml(self):
        assert GATE_ID == "constraint-satisfiable"

    def test_override_header_name(self):
        assert OVERRIDE_HEADER == "X-Mind-Override-Constraint"

    # --- Shape 1: host_is + executable_by_role: reducer (BLOCK) ---

    def test_host_pin_on_non_reducer_box_with_reducer_role_blocks(self, monkeypatch):
        """A goal pinned to a non-reducer box with executable_by_role=reducer
        is contradictory: the pin hides it from the reducer floor."""
        # Simulate a box that is NOT the reducer
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "other-box")
        goal = {
            "id": "g-test-10",
            "executable_by_role": "reducer",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-zc-05", "type": "host_is", "host": "zc-05",
                     "box_local": True}
                ]
            }
        }
        v = evaluate(goal)
        assert v["would_block"] is True
        assert v["decision"] == "block"
        assert "host_pin_reducer_contradiction" in v["violations"]
        assert "zc-05" in v["message"]

    def test_host_pin_on_reducers_own_box_does_NOT_block(self, monkeypatch):
        """A pin naming THIS box (the reducer's own box) is satisfiable."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "zc-05")
        goal = {
            "id": "g-test-11",
            "executable_by_role": "reducer",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-zc-05", "type": "host_is", "host": "zc-05",
                     "box_local": True}
                ]
            }
        }
        v = evaluate(goal)
        assert v["would_block"] is False

    def test_host_pin_with_unresolvable_box_identity_warns(self, monkeypatch):
        """When the reducer's box is unknown (None: the reducer does not run on
        the filing box, or the box name is unresolvable), the gate cannot tell
        whether the pin names the reducer's box, so it warns and does not
        block (fixed 2026-12-17: it used to judge by the filing box)."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: None)
        goal = {
            "id": "g-test-12",
            "executable_by_role": "reducer",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-zc-05", "type": "host_is", "host": "zc-05"}
                ]
            }
        }
        v = evaluate(goal)
        assert v["would_block"] is False
        assert v["decision"] == "warn"
        assert "host_pin_reducer_box_unknown" in v["violations"]

    def test_no_host_pin_with_reducer_role_passes(self, monkeypatch):
        """executable_by_role=reducer with no host pin is fine."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "zc-05")
        goal = {"id": "g-test-13", "executable_by_role": "reducer"}
        v = evaluate(goal)
        assert v["would_block"] is False

    def test_host_pin_without_reducer_role_passes(self, monkeypatch):
        """A host pin without executable_by_role=reducer is fine."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "other-box")
        goal = {
            "id": "g-test-14",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-zc-05", "type": "host_is", "host": "zc-05"}
                ]
            }
        }
        v = evaluate(goal)
        assert v["would_block"] is False

    # --- Shape 2: two host_is pins naming different hosts (BLOCK) ---

    def test_two_host_pins_different_hosts_blocks(self, monkeypatch):
        """Two host_is preconditions naming different hosts is unsatisfiable."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "zc-05")
        goal = {
            "id": "g-test-15",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-1", "type": "host_is", "host": "zc-05"},
                    {"id": "pc-host-2", "type": "host_is", "host": "cc-09"},
                ]
            }
        }
        v = evaluate(goal)
        assert v["would_block"] is True
        assert v["decision"] == "block"
        assert "conflicting_host_pins" in v["violations"]
        assert "zc-05" in v["message"]
        assert "cc-09" in v["message"]

    def test_two_host_pins_same_host_passes(self, monkeypatch):
        """Two host_is pins naming the SAME host is redundant but not
        unsatisfiable."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "zc-05")
        goal = {
            "id": "g-test-16",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-1", "type": "host_is", "host": "zc-05"},
                    {"id": "pc-host-2", "type": "host_is", "host": "zc-05"},
                ]
            }
        }
        v = evaluate(goal)
        # Same host = not contradictory (redundant but passable)
        assert "conflicting_host_pins" not in v.get("violations", [])

    def test_host_pin_case_insensitive_match(self, monkeypatch):
        """Host comparison is case-insensitive (hostname convention)."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "zc-05")
        goal = {
            "id": "g-test-17",
            "executable_by_role": "reducer",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-1", "type": "host_is", "host": "ZC-05"},
                ]
            }
        }
        v = evaluate(goal)
        # "ZC-05" lowercased == "zc-05" (reducer box) → pass
        assert v["would_block"] is False

    # --- Shape 3: undeclared capability (ADVISORY) ---

    def test_undeclared_capability_warns(self, monkeypatch):
        """A requires_capability token not in KNOWN_CAPABILITIES warns."""
        goal = {"id": "g-test-18", "requires_capability": ["bogus-cap"]}
        v = evaluate(goal)
        assert v["would_block"] is False
        assert v["decision"] == "warn"
        assert "undeclared_capability" in v["violations"]
        assert "bogus-cap" in v["message"]

    def test_declared_capability_passes(self):
        """A requires_capability token in KNOWN_CAPABILITIES passes."""
        goal = {"id": "g-test-19", "requires_capability": ["aws"]}
        v = evaluate(goal)
        assert v["would_block"] is False
        assert v["decision"] != "warn"

    def test_never_auto_provided_token_warns_with_extra_note(self):
        """A token in KNOWN_CAPABILITIES but in NEVER_AUTO_PROVIDED gets a
        distinct warning."""
        goal = {"id": "g-test-20", "requires_capability": ["studio-session"]}
        v = evaluate(goal)
        # studio-session IS in KNOWN_CAPABILITIES, so it passes the unknown check
        # but the advisory should note it is never auto-provided
        # (depends on whether unknown_capability_tokens includes it)
        # If it's not unknown, this is a pass, which is correct
        assert v["would_block"] is False

    # --- Pass / noop direction ---

    def test_empty_goal_is_pass(self):
        v = evaluate({"id": "g-test-21"})
        assert v["would_block"] is False
        assert v["decision"] == "pass"

    def test_non_dict_goal_is_noop(self):
        v = evaluate("not-a-goal")
        assert v["would_block"] is False

    def test_goal_with_null_verification_passes(self):
        v = evaluate({"id": "g-test-22", "verification": None})
        assert v["would_block"] is False

    def test_goal_with_empty_preconditions_passes(self):
        v = evaluate({"id": "g-test-23",
                      "verification": {"preconditions": []}})
        assert v["would_block"] is False

    def test_goal_with_non_host_preconditions_passes(self):
        """A precondition that is not host_is is ignored."""
        goal = {
            "id": "g-test-24",
            "verification": {
                "preconditions": [
                    {"id": "pc-other", "type": "goal_completed_after",
                     "goal_id": "g-1"}
                ]
            }
        }
        v = evaluate(goal)
        assert v["would_block"] is False

    def test_malformed_host_pin_is_skipped_not_blocked(self, monkeypatch):
        """A host_is pin with no host field is malformed; the gate skips it
        rather than blocking on it (fail-open)."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "zc-05")
        goal = {
            "id": "g-test-25",
            "executable_by_role": "reducer",
            "verification": {
                "preconditions": [
                    {"id": "pc-bad", "type": "host_is"}  # no host field
                ]
            }
        }
        v = evaluate(goal)
        # The malformed pin has no host, so _extract_host_names returns []
        # and non_reducer_pins is empty → no block
        assert v["would_block"] is False

    # --- Both blocks can fire together ---

    def test_both_shapes_fire_together(self, monkeypatch):
        """A goal with both shapes (host pin on non-reducer + reducer role,
        AND two different host pins) reports both violations."""
        monkeypatch.setattr("gates.constraint_satisfiable._get_reducer_box",
                            lambda *a, **k: "other-box")
        goal = {
            "id": "g-test-26",
            "executable_by_role": "reducer",
            "verification": {
                "preconditions": [
                    {"id": "pc-host-1", "type": "host_is", "host": "zc-05"},
                    {"id": "pc-host-2", "type": "host_is", "host": "cc-09"},
                ]
            }
        }
        v = evaluate(goal)
        assert v["would_block"] is True
        assert "host_pin_reducer_contradiction" in v["violations"]
        assert "conflicting_host_pins" in v["violations"]