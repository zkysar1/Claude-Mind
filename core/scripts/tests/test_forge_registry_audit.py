"""Tests for forge-registry-audit.py (/forge-skill check). Injected runner, no live store."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fra", HERE.parent / "forge-registry-audit.py")
fra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fra)

REGISTRY = """skills:
  deploy-retry:
    parent: deploy-ops
    forged_by: alpha
    gap_ref: gap-001
  tidy-logs:
    parent: log-hygiene
    gap_ref: gap-002
"""
GAPS = {"gaps": [{"id": "gap-001", "status": "forged", "encounter_log": [1, 2]},
                 {"id": "gap-002", "status": "forged", "encounter_log": [1, 2, 3, 4, 5, 6]}]}
LEVELS = {"deploy-ops": "EXPLOIT", "log-hygiene": "CALIBRATE"}


class Runner:
    def __init__(self, rcs=None, registry=REGISTRY, gaps=GAPS, levels=LEVELS, fail_reads=()):
        self.rcs, self.registry, self.gaps, self.levels = rcs or {}, registry, gaps, levels
        self.fail_reads, self.calls = set(fail_reads), []

    def __call__(self, cmd):
        self.calls.append(cmd)
        script = Path(cmd[1]).name
        if script == "world-cat.sh":
            return (1, "") if "world" in self.fail_reads else (0, self.registry)
        if script == "meta-read.sh":
            return (1, "") if "meta" in self.fail_reads else (0, json.dumps(self.gaps))
        if script == "tree-read.sh":
            node = cmd[-1]
            if node not in self.levels:
                return 1, "ERROR: node not found"
            return 0, json.dumps({"key": node, "capability_level": self.levels[node]})
        rc = self.rcs.get(script, 0)
        return rc, f"{'PASS' if rc == 0 else 'FAIL'}: {script}"


def _check(result, name):
    return next(c for c in result["checks"] if c["name"] == name)


def test_runs_every_sub_audit_and_reports_their_status():
    r = Runner(rcs={"audit-skill-gap-forge-claims.py": 1, "skill-gaps-validate.sh": 2})
    out = fra.audit(run=r)
    assert _check(out, "tagging")["status"] == "pass"
    assert _check(out, "forge_claims")["status"] == "fail"
    assert _check(out, "gaps_schema")["status"] == "error"
    assert out["verdict"] == "fail"
    assert "forge_claims: fail" in out["findings"] and "gaps_schema: error" in out["findings"]


def test_missing_forged_by_is_a_failure():
    out = fra.audit(run=Runner())
    assert _check(out, "forged_by")["findings"] == ["tidy-logs: missing forged_by"]
    assert out["verdict"] == "fail"


def test_registry_size_and_log_length_are_not_findings():
    reg = REGISTRY.replace("parent: log-hygiene\n", "parent: deploy-ops\n    forged_by: beta\n")
    gaps = {"gaps": [{"id": f"gap-{n:03d}", "encounter_log": [1] * 60} for n in range(1, 701)]}
    out = fra.audit(run=Runner(registry=reg, gaps=gaps))
    assert out["verdict"] == "ok" and out["findings"] == [] and out["gaps"] == 700


def test_tree_below_exploit_and_unreadable_parent_are_warnings_only():
    reg = REGISTRY.replace("tidy-logs:\n    parent: log-hygiene\n",
                           "tidy-logs:\n    parent: log-hygiene\n    forged_by: beta\n")
    reg += "  ghost-node:\n    parent: nowhere\n    forged_by: beta\n"
    gaps = {"gaps": [{"id": "gap-001", "encounter_log": [1]}]}
    out = fra.audit(run=Runner(registry=reg, gaps=gaps))
    assert out["verdict"] == "warn"
    assert out["tree_notes"] == ["ghost-node: parent node nowhere not readable in the tree",
                                 "tidy-logs: parent node log-hygiene is at CALIBRATE, below EXPLOIT"]


def test_tree_node_is_read_once_per_parent():
    reg = REGISTRY + "  deploy-rollback:\n    parent: deploy-ops\n    forged_by: alpha\n"
    r = Runner(registry=reg)
    fra.audit(run=r)
    reads = [c for c in r.calls if Path(c[1]).name == "tree-read.sh" and c[-1] == "deploy-ops"]
    assert len(reads) == 1


def test_all_clean_is_ok():
    reg = REGISTRY.replace("parent: log-hygiene\n", "parent: deploy-ops\n    forged_by: beta\n")
    gaps = {"gaps": [{"id": "gap-001", "encounter_log": [1]}]}
    out = fra.audit(run=Runner(registry=reg, gaps=gaps))
    assert out["verdict"] == "ok" and out["findings"] == [] and out["skills"] == 2


@pytest.mark.parametrize("store", ["world", "meta"])
def test_unreadable_store_raises_not_a_clean_pass(store):
    with pytest.raises(RuntimeError):
        fra.audit(run=Runner(fail_reads={store}))
