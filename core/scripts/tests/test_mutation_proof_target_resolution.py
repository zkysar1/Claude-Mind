"""A relative --target that names a DIFFERENT file from the caller's cwd and from --workdir is refused.

THE DEFECT (2026-11-19). mutation-proof-test.sh resolves a relative --target against the caller's cwd and
falls back to --workdir only when the cwd path is absent (guard-1656, strictly additive), while --test-cmd
runs in --workdir. A partition proof driven from the repo root against a scratch COPY of the repo layout
therefore sabotaged the LIVE file and ran the tests against the untouched copy: 11 of 11 mutants read
VACUOUS, and each live file sat mutated for one test run before its byte-verified restore. With absolute
targets the same plan killed 11 of 11.

THE FIX this file pins:
  1. mutation-proof-test.sh refuses (rc 2, no verdict, both paths named, no backup taken) when a relative
     --target exists under both bases as different files. The same file from both bases, a workdir-only
     file and an absolute target all proceed as before.
  2. mutation-partition-proof.sh keeps the prover's stderr, so a refusal shows as the row's reason and on
     the run's stderr instead of as a bare SURVIVOR with no reason.

To mutation-prove these tests, point MUTATION_PROOF_SCRIPT / MUTATION_PARTITION_PROOF_SCRIPT at copies:
the prover refuses to mutate itself, and a live script is never mutated in place (guard-6701).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
PROVER = Path(os.environ.get("MUTATION_PROOF_SCRIPT") or SCRIPTS / "mutation-proof-test.sh")
PARTITION = Path(os.environ.get("MUTATION_PARTITION_PROOF_SCRIPT") or SCRIPTS / "mutation-partition-proof.sh")

BODY = "alpha = 1\nbeta = 2\n"
CHECK = "grep -q '^alpha = 1$' target.txt\n"
SUB = ["--sabotage-old", "alpha = 1", "--sabotage-new", "alpha = 99"]


@pytest.fixture
def bed(tmp_path):
    """caller/ holds its own target.txt (the live file); work/ holds a copy and the check that reads it."""
    for d in ("caller", "work", "tmp"):
        (tmp_path / d).mkdir()
    (tmp_path / "caller" / "target.txt").write_text(BODY, encoding="utf-8")
    (tmp_path / "work" / "target.txt").write_text(BODY, encoding="utf-8")
    (tmp_path / "work" / "check.sh").write_text(CHECK, encoding="utf-8")
    return tmp_path


def _env(bed):
    # A private TMPDIR: the prover keeps its backup there, so "no backup was taken" is checkable.
    return dict(os.environ, TMPDIR=str(bed / "tmp"))


def prove(bed, target, cwd):
    return subprocess.run(
        [BASH, PROVER.as_posix(), "--target", str(target), "--workdir", str(bed / "work"),
         "--test-cmd", "bash check.sh", *SUB],
        cwd=str(cwd), capture_output=True, text=True, timeout=180, env=_env(bed))


def verdict(proc):
    i = proc.stdout.find("{")
    assert i >= 0, f"no JSON verdict; rc={proc.returncode} stderr={proc.stderr[-400:]}"
    return json.loads(proc.stdout[i:])


def text(path):
    return path.read_text(encoding="utf-8")


def test_a_relative_target_naming_two_files_is_refused_and_nothing_is_touched(bed):
    proc = prove(bed, "target.txt", bed / "caller")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert proc.stdout.strip() == "", "a refusal emits no verdict"
    assert "names two different files" in proc.stderr
    assert str((bed / "caller" / "target.txt").resolve()) in proc.stderr
    assert str((bed / "work" / "target.txt").resolve()) in proc.stderr
    assert text(bed / "caller" / "target.txt") == BODY
    assert text(bed / "work" / "target.txt") == BODY
    assert list((bed / "tmp").glob("mutation-proof-backup-*/*")) == [], "refused before any backup"


def test_positive_control_a_relative_target_only_under_the_workdir_resolves_there(bed):
    (bed / "caller" / "target.txt").unlink()
    proc = prove(bed, "target.txt", bed / "caller")
    v = verdict(proc)
    assert proc.returncode == 0 and v["verdict"] == "PASS", v
    assert text(bed / "work" / "target.txt") == BODY


def test_a_relative_target_naming_one_file_from_both_bases_proceeds(bed):
    proc = prove(bed, "target.txt", bed / "work")  # the cwd IS the workdir
    v = verdict(proc)
    assert proc.returncode == 0 and v["verdict"] == "PASS", v


def test_an_absolute_target_proceeds_and_leaves_the_callers_file_alone(bed):
    proc = prove(bed, bed / "work" / "target.txt", bed / "caller")
    v = verdict(proc)
    assert proc.returncode == 0 and v["verdict"] == "PASS", v
    assert text(bed / "caller" / "target.txt") == BODY


def test_a_target_that_is_the_prover_under_another_name_is_refused(bed):
    """The self-mutation refusal compares FILES, not path text (). A hard link is a second name
    for one file on every platform, so this pins it on Linux as well; on Git Bash the text compare also
    missed C:/x against /c/x. A COPY of the prover runs, so a run that is not refused never touches the
    live script (guard-6701)."""
    copy = bed / "prover" / "mutation-proof-test.sh"
    copy.parent.mkdir()
    copy.write_bytes(PROVER.read_bytes())
    alias = bed / "prover" / "alias.sh"
    os.link(copy, alias)
    before = copy.read_bytes()
    proc = subprocess.run(
        [BASH, copy.as_posix(), "--target", alias.as_posix(), "--workdir", str(bed / "work"),
         "--test-cmd", "bash check.sh", *SUB],
        cwd=str(bed / "caller"), capture_output=True, text=True, timeout=180, env=_env(bed))
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "is this script itself" in proc.stderr, proc.stderr
    assert copy.read_bytes() == before
    assert list((bed / "tmp").glob("mutation-proof-backup-*/*")) == [], "refused before any backup"


def test_the_partition_prover_reports_the_refusal_instead_of_a_bare_survivor(bed):
    plan = bed / "plan.json"
    plan.write_text(json.dumps({
        "target": "target.txt", "workdir": str(bed / "work"), "test_cmd": "bash check.sh",
        "mutations": [{"name": "m1", "case": "alpha", "sabotage_old": "alpha = 1", "sabotage_new": "alpha = 99"}],
    }), encoding="utf-8")
    proc = subprocess.run([BASH, PARTITION.as_posix(), "--plan", str(plan)], cwd=str(bed / "caller"),
                          capture_output=True, text=True, timeout=300, env=_env(bed))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    row = json.loads(proc.stdout[proc.stdout.find("{"):])["rows"][0]
    assert row["verdict"] is None and row["killed"] is False, row
    assert "names two different files" in (row["reason"] or ""), row
    assert "no verdict: ERROR:" in proc.stderr
    assert text(bed / "caller" / "target.txt") == BODY
