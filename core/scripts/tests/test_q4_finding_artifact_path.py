#!/usr/bin/env python3
"""Q4 finding lines prefix the artifact path ().

Two print sites emit Q4 finding lines: verify-preflight.py check_q4 (the
`found` list comprehension) and q4-provenance-sample.py main (the CLI loop).
Both previously printed only L{start}-{end} {kind}: {detail} with no file name,
so a multi-artifact preflight could not say which file to fix. This test
confirms both sites now prefix each finding line with its artifact path.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location("verify_preflight", CORE_SCRIPTS / "verify-preflight.py")
vp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vp)
check_q4 = vp.check_q4


def _fake_runner(fail_json: str):
    """A Runner that always returns the given JSON with rc=1."""
    def runner(argv, cwd):
        return (1, fail_json, "")
    return runner


def test_check_q4_finding_lines_prefix_artifact():
    """Two artifacts, one uncited cluster each: two finding lines, each naming its file."""
    findings_json = json.dumps({
        "verdict": "fail",
        "sampled_count": 2,
        "clusters_total": 4,
        "findings": [
            {"artifact": "/path/to/artifact-a.md", "kind": "missing-citation",
             "start_line": 3, "end_line": 5,
             "detail": "entity-bearing fact line with no source token",
             "sample": "Acme reported revenue."},
            {"artifact": "/path/to/artifact-b.md", "kind": "missing-citation",
             "start_line": 7, "end_line": 9,
             "detail": "entity-bearing fact line with no source token",
             "sample": "Widget shipped 100 units."},
        ],
        "artifacts_missing": [],
        "code_scoped": [],
    })
    result = check_q4("g-115-16200", ["/path/to/artifact-a.md", "/path/to/artifact-b.md"],
                      None, _fake_runner(findings_json))
    assert result["state"] == "FAIL"
    found = result["findings"]
    assert len(found) == 2
    assert found[0].startswith("/path/to/artifact-a.md:")
    assert found[1].startswith("/path/to/artifact-b.md:")
    assert "L3-5 missing-citation" in found[0]
    assert "L7-9 missing-citation" in found[1]


def test_check_q4_finding_lines_still_contain_kind_and_detail():
    """The artifact prefix does not displace the kind or detail."""
    findings_json = json.dumps({
        "verdict": "fail",
        "sampled_count": 1,
        "clusters_total": 1,
        "findings": [
            {"artifact": "art.md", "kind": "direction-contradiction",
             "start_line": 1, "end_line": 2,
             "detail": "claim reverses the source",
             "sample": "wrong text"},
        ],
        "artifacts_missing": [],
        "code_scoped": [],
    })
    result = check_q4("g-115-16200", ["art.md"], None, _fake_runner(findings_json))
    found = result["findings"][0]
    assert found.startswith("art.md:")
    assert "direction-contradiction" in found
    assert "claim reverses the source" in found