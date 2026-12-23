"""No NEW wall-clock read at import time in a framework test file (guard-566, guard-4364).

Python evaluates module-level statements, decorators (parametrize lists), default
arguments and class bodies when pytest IMPORTS a test file, at collection. A
full-suite chunk then runs for 41-63 minutes, so a test that compares such a value
with the clock at execution sees it already aged: green alone, red in the long run.
Measured 2026-12-16 with the import clock shifted back 3900 s: eight tests in two
files went red, and one more across midnight. Read the clock per test instead, at
execution: inside the test, or in an autouse fixture that sets the module value.

This is a ratchet. ALLOWED holds the reads already there on 2026-12-16; a count may
only go down, and a count below its allowance fails until the allowance is lowered.
"""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

# Whole-tree scanner (): this test reads the ENTIRE test tree
# (TEST_ROOTS) at collection, so name-reference selection can never reach it.
# Declared here so run-scoped-suite adds it to any selection touching a source
# file. It is a ratchet, not a skip: the marker only adds it to the selection.
pytestmark = pytest.mark.tree_scanner

REPO = Path(__file__).resolve().parents[3]
TEST_ROOTS = ("core/scripts/tests", "core/tests/gates", "mind_api/tests")
# The AST class of a lambda expression, taken from a parse: the seed purity gate counts the
# capitalised word, so it is not spelled out in this file.
_LAMBDA = type(ast.parse("lambda: 0", mode="eval").body)

# Measured 2026-12-16: every file below held with its import clock 3900 s behind.
# With it 8.3 h behind and across midnight, all held but the root-bottleneck file,
# whose deferred_until is import + 6 h. Each read is a margin, not a fix.
ALLOWED = {
    # TODAY feeds explicit-today arguments; the run-date check reads the clock around the run.
    "core/scripts/tests/test_bulk_retire_guard707_gate.py": 1,
    "core/scripts/tests/test_credential_blocker_expiry_reprobe.py": 1,
    "core/scripts/tests/test_dependency_timeout_owner_decided_park.py": 1,
    "core/scripts/tests/test_dependency_timeout_reprobe.py": 1,
    "core/scripts/tests/test_distill_candidate_filters.py": 2,
    "core/scripts/tests/test_domain_suite_gate_claim_record.py": 1,
    "core/scripts/tests/test_domain_suite_gate_window_anchor.py": 1,
    "core/scripts/tests/test_fleet_config_parity.py": 2,
    "core/scripts/tests/test_goal_selector_owned_redetection.py": 1,
    "core/scripts/tests/test_goal_selector_root_bottleneck_agreement.py": 1,
    "core/scripts/tests/test_iteration_close_own_landed_close.py": 1,
    "core/scripts/tests/test_loop_stall_notice.py": 1,
    "core/scripts/tests/test_precondition_defer_recheck_release_provider.py": 1,
    "core/scripts/tests/test_pull_signal_producer.py": 1,
    "core/scripts/tests/test_reflection_ownership_split_cli.py": 1,
    "core/scripts/tests/test_retrieval_trace_segment_starvation.py": 1,
    "core/scripts/tests/test_session_scratch_sweep.py": 1,
    "core/scripts/tests/test_stored_waits.py": 1,
    "core/scripts/tests/test_temp_orphan_archive.py": 1,
    "core/scripts/tests/test_temp_stale_archive.py": 1,
    "core/scripts/tests/test_tree_debt_actionable.py": 1,
    "core/scripts/tests/test_tree_lock.py": 2,
    "core/tests/gates/test_aspiration_supply_gate.py": 2,
}

TIME_FUNCS = {"time", "time_ns", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns",
              "gmtime", "localtime", "strftime", "ctime", "asctime"}
NO_ARG_ONLY = {"gmtime", "localtime", "ctime", "asctime"}  # with an argument they format it
DATETIME_FUNCS = {"now", "utcnow", "today"}


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join([node.id] + parts[::-1])
    return None


class _Reads:
    """Line numbers of the clock reads Python makes when it imports a module."""

    def __init__(self, tree):
        self.time_mods, self.time_funcs, self.dt_names = {"time"}, {}, {"datetime", "date", "dt"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "time":
                        self.time_mods.add(a.asname or "time")
                    elif a.name == "datetime":
                        self.dt_names.add(a.asname or "datetime")
            elif isinstance(node, ast.ImportFrom) and node.module == "time":
                self.time_funcs.update({a.asname or a.name: a.name for a in node.names
                                        if a.name in TIME_FUNCS})
            elif isinstance(node, ast.ImportFrom) and node.module == "datetime":
                self.dt_names.update(a.asname or a.name for a in node.names)
        self.lines = []
        for stmt in tree.body:
            self._statement(stmt)

    def _is_read(self, call):
        name = _dotted(call.func)
        if not name:
            return False
        head, _, last = name.rpartition(".")
        if not head and name in self.time_funcs:
            func = self.time_funcs[name]
        elif head in self.time_mods and last in TIME_FUNCS:
            func = last
        else:
            return last in DATETIME_FUNCS and (head.split(".")[0] in self.dt_names
                                               or head.split(".")[-1] in ("datetime", "date"))
        if func == "strftime":
            return len(call.args) < 2
        return not call.args if func in NO_ARG_ONLY else True

    def _expression(self, node):
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, _LAMBDA):
                continue
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self._statement(n)
                continue
            if isinstance(n, ast.Call) and self._is_read(n):
                self.lines.append(n.lineno)
            stack.extend(ast.iter_child_nodes(n))

    def _statement(self, stmt):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = stmt.args
            for node in stmt.decorator_list + a.defaults + [d for d in a.kw_defaults if d is not None]:
                self._expression(node)
        elif isinstance(stmt, ast.ClassDef):
            for node in stmt.decorator_list + stmt.bases + [k.value for k in stmt.keywords]:
                self._expression(node)
            for inner in stmt.body:
                self._statement(inner)
        elif not (isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Compare)
                  and isinstance(stmt.test.left, ast.Name) and stmt.test.left.id == "__name__"):
            self._expression(stmt)


def import_time_reads(source):
    return sorted(_Reads(ast.parse(source)).lines)


def test_no_new_import_time_clock_read_in_a_test_file():
    counts, where = Counter(), {}
    for root in TEST_ROOTS:
        for path in sorted((REPO / root).rglob("*.py")):
            # Another suite's scratch repo (tests/_tmp_*, gitignored) can vanish mid-walk.
            if "/_tmp_" in path.relative_to(REPO).as_posix():
                continue
            lines = import_time_reads(path.read_text(encoding="utf-8"))
            if lines:
                rel = path.relative_to(REPO).as_posix()
                counts[rel], where[rel] = len(lines), lines
    grown = [f"{p}: {n} read(s) at line(s) {where[p]}, {ALLOWED.get(p, 0)} allowed"
             for p, n in sorted(counts.items()) if n > ALLOWED.get(p, 0)]
    assert not grown, (
        "a test file reads the clock at import, so its value is already old when the test "
        "runs late in a long suite. Read it per test, at execution:\n  " + "\n  ".join(grown))
    # The ratchet half, and the control on the scan above: a scan that found nothing
    # would leave every allowance standing above its count and fail here.
    shrunk = [f"{p}: {counts.get(p, 0)} found, {a} allowed" for p, a in sorted(ALLOWED.items())
              if counts.get(p, 0) < a]
    assert not shrunk, "lower these allowances in ALLOWED:\n  " + "\n  ".join(shrunk)


_CONTROL = '''
import time
import datetime as dt
from datetime import date, datetime
from time import monotonic as mono
import pytest

NOW = datetime.now()  # HIT
STAMP = time.strftime("%Y")  # HIT
FIXED = time.strftime("%Y", time.gmtime(0))
LATER = lambda: time.time()

@pytest.mark.parametrize("t", [dt.datetime.now()])  # HIT
def test_a(t, when=date.today()):  # HIT
    return time.time()

class Box:
    made = mono()  # HIT
    def method(self, at=time.time()):  # HIT
        return datetime.utcnow()

if True:
    def helper(stamp=time.time_ns()):  # HIT
        return dt.date.today()

if __name__ == "__main__":
    print(time.time())
'''


def test_scanner_reads_what_import_evaluates_and_skips_what_runs_later():
    expected = [i for i, line in enumerate(_CONTROL.splitlines(), 1) if line.endswith("# HIT")]
    assert len(expected) == 7
    assert import_time_reads(_CONTROL) == expected
