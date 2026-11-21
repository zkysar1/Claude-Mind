"""audit-skill-gap-forge-claims.py: phantom forges and dangling gap_refs ()."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "audit-skill-gap-forge-claims.py"
_spec = importlib.util.spec_from_file_location("audit_forge_claims", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def run(gaps, skills, present=()):
    return mod.audit({"gaps": gaps}, {"skills": skills}, lambda n: n in present)


def test_consistent_registry_is_clean():
    f, c = run([{"id": "gap-001", "status": "forged", "forged_into": "s1"}],
               {"s1": {"gap_ref": "gap-001"}}, present={"s1"})
    assert f == [] and c["forged_claims"] == 1 and c["gap_refs"] == 1


def test_forged_status_without_forged_into_is_a_phantom():
    f, _ = run([{"id": "gap-002", "status": "forged"}], {})
    assert len(f) == 1 and "gap-002" in f[0] and "names no forged_into" in f[0]


def test_forged_into_missing_from_registry_and_skill_md_is_two_findings():
    f, _ = run([{"id": "gap-011", "status": "registered", "forged_into": "ship-x"}], {})
    assert len(f) == 2 and all("gap-011" in x for x in f)


def test_annotated_forged_into_resolves_on_its_leading_name():
    f, _ = run([{"id": "gap-074", "status": "forged",
                 "forged_into": "env-list-baseline (extension: world/scripts/x.sh)"}],
               {"env-list-baseline": {}}, present={"env-list-baseline"})
    assert f == []


def test_dangling_gap_ref_is_reported_and_zero_padding_is_not_applied():
    f, _ = run([{"id": "gap-012"}], {"s1": {"gap_ref": "gap-12"}})
    assert len(f) == 1 and "DANGLING REF" in f[0] and "gap-12" in f[0]


def test_null_gap_ref_is_ignored():
    f, c = run([{"id": "gap-001"}], {"s1": {"gap_ref": None}, "s2": {}})
    assert f == [] and c["gap_refs"] == 0


def test_cli_exit_codes(tmp_path):
    g = tmp_path / "g.yaml"; s = tmp_path / "s.yaml"; d = tmp_path / "skills"
    g.write_text(yaml.safe_dump({"gaps": [{"id": "gap-001", "status": "forged", "forged_into": "s1"}]}))
    s.write_text(yaml.safe_dump({"skills": {"s1": {"gap_ref": "gap-001"}}}))
    (d / "s1").mkdir(parents=True); (d / "s1" / "SKILL.md").write_text("x")
    ok = subprocess.run([sys.executable, str(SCRIPT), str(g), str(s), str(d)], capture_output=True, text=True)
    assert ok.returncode == 0 and "PASS" in ok.stdout, ok.stderr
    (d / "s1" / "SKILL.md").unlink()
    bad = subprocess.run([sys.executable, str(SCRIPT), str(g), str(s), str(d)], capture_output=True, text=True)
    assert bad.returncode == 1 and "PHANTOM FORGE" in bad.stderr
    g.write_text(yaml.safe_dump({"gaps": []})); s.write_text(yaml.safe_dump({"skills": {}}))
    empty = subprocess.run([sys.executable, str(SCRIPT), str(g), str(s), str(d)], capture_output=True, text=True)
    assert empty.returncode == 2, "an empty scan must not read as a pass"
