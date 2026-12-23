"""consolidate Step 9.5 (transfer profile) is retired.

The step had the model read meta/experiments/completed-experiments.yaml on
every consolidation, filter the adopted experiments, and write them to
meta/transfer-profile.yaml. Nothing reads that file: `meta-transfer.sh export`
builds its bundle from the strategy files. These tests pin both halves.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md"
DIGEST = ROOT / "core" / "config" / "consolidation-housekeeping.md"


def test_skill_has_no_transfer_profile_write():
    text = SKILL.read_text(encoding="utf-8")
    assert "Edit transfer-profile.yaml" not in text
    assert "meta-read.sh experiments/completed-experiments.yaml" not in text
    assert "Step 9.5 Transfer Profile" not in text
    assert "9.5. Transfer profile: retired." in text


def test_digest_has_no_step_9_5():
    text = DIGEST.read_text(encoding="utf-8")
    assert "Transfer Profile" not in text
    assert "transfer-profile.yaml" not in text


def test_no_script_reads_the_profile():
    readers = []
    for base in (ROOT / "core" / "scripts", ROOT / "mind_api" / "src"):
        for f in base.rglob("*.py"):
            if "tests" in f.parts or f.name == "meta-init.py":
                continue
            if "transfer-profile" in f.read_text(encoding="utf-8", errors="replace"):
                readers.append(str(f.relative_to(ROOT)))
    assert readers == []


def test_stop_handoff_step9_still_extracts():
    spec = importlib.util.spec_from_file_location(
        "shc_for_transfer_test", ROOT / "core" / "scripts" / "stop_handoff_check.py")
    shc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shc)
    got = shc.extract_step9(DIGEST)
    assert got.startswith("## Step 9: Continuation Handoff")
    assert "handoff.yaml" in got and "CONSOLIDATION CHECKLIST" not in got
