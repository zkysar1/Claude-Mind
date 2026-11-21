"""piped-test-run-detector.py reads the registry and flags an uncaptured piped pytest check ().

The old guard read SKILL.md, which has held no `Bash (` lines since the checks moved to the
registry, so it always passed. These tests pin the three things that make the new detector
real: it FAILs on a planted piped check, it stays quiet on the captured form, and the live
registry is clean (nothing it scans is vacuous).
"""

import json
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "piped-test-run-detector.py"
LIVE = Path(__file__).resolve().parents[2] / "config" / "verify-learning-checks.jsonl"

PIPED = "   Bash (planted-piped): N=$(py -3 -m pytest t.py -o addopts= 2>&1 | grep -oE '[0-9]+ passed' | head -1) && echo PASS || echo FAIL\n"
PIPED_BUT_EXIT_READ = "   Bash (planted-pipestatus): O=$(py -3 -m pytest t.py -o addopts= 2>&1 | tee out.txt); [ \"${PIPESTATUS[0]}\" -eq 0 ] && echo PASS || echo FAIL\n"
CAPTURED = "   Bash (planted-captured): O=$(py -3 -m pytest t.py -o addopts= 2>&1); rc=$?; [ \"$rc\" -eq 0 ] && echo PASS || echo FAIL\n"


def run(registry):
    proc = subprocess.run([sys.executable, str(SCRIPT), str(registry)], capture_output=True, text=True, timeout=60)
    return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])


def write_registry(tmp_path, *raws):
    path = tmp_path / "reg.jsonl"
    rows = [{"k": "bash_named", "raw": r, "s": 0, "x": "T", "i": r.split("(")[1].split(")")[0]} for r in raws]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_a_planted_piped_check_is_flagged(tmp_path):
    rc, out = run(write_registry(tmp_path, PIPED))
    assert rc == 1
    assert out["verdict"] == "FLAGGED"
    assert out["flagged"] == ["planted-piped"]


def test_the_captured_form_is_clean(tmp_path):
    rc, out = run(write_registry(tmp_path, CAPTURED))
    assert rc == 0
    assert out["verdict"] == "CLEAN"
    assert out["records_scanned"] == 1


def test_a_pipe_that_still_reads_pytests_own_status_is_clean(tmp_path):
    rc, out = run(write_registry(tmp_path, PIPED_BUT_EXIT_READ))
    assert rc == 0
    assert out["verdict"] == "CLEAN"


def test_an_empty_registry_cannot_check_rather_than_read_clean(tmp_path):
    path = tmp_path / "empty.jsonl"
    path.write_text(json.dumps({"k": "outside", "raw": "x\n"}) + "\n", encoding="utf-8")
    rc, out = run(path)
    assert rc == 2
    assert out["verdict"] == "CANNOT_CHECK"


def test_the_live_registry_is_clean_and_non_vacuous():
    rc, out = run(LIVE)
    assert rc == 0, out
    assert out["records_scanned"] > 1000
