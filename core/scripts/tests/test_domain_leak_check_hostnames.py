"""test_domain_leak_check_hostnames.py --  regression.

`domain-leak-check.sh --hostnames` is REPORT SCOPE: an opt-in that adds the box-hostname
class (two series) to the scan, so the backlog can be counted before anything blocks on it
(guard-1426). These tests pin what makes that safe:

  (a) DEFAULT UNCHANGED  without the flag a planted hostname is not counted. The flag must
                         never turn a clean default run red for the callers that run it
                         today (pre-commit, seed preflight, /verify-learning).
  (b) THE CLASS COUNTS   with the flag the planted hostname is a LEAK, in both series, and
                         only as a whole word (each term is a basic regex handed to grep -w).
  (c) SAME EXEMPTIONS    a test file and a file carrying the exemption marker stay out,
                         exactly as they do for every other term.
  (d) MEASUREMENT FORM   --hostnames-only (the hostname ratchet's reading) runs the two
                         patterns alone: no blocklist terms, no marker audit, no gate-log
                         firings, and one MEASURED line saying what it measured.

Plus the one defect the design can hide: a blocklist whose last line has no newline must not
fuse with the first class term on the fallback path that `cat`s the file raw.

Hermetic: the script runs from a COPY inside a tmp project with a synthetic blocklist (a
symlink would scan the real tree and write real gate telemetry). The hostnames below are
assembled from parts, so this file adds none to the census it is a regression test for.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import BASH  # noqa: E402

GATE_FILES = ("domain-leak-check.sh", "_domain_leak_marker.py", "_seed_engine.py",
              "_seed_local_overlay.py", "_seed_transforms.py", "_exec_bits.py",
              "_peer_registry.py", "_domain_terms.py", "_python_launcher.sh")
MANIFEST = {"version": 1, "min_skill_version": 1, "max_skill_version": 1,
            "include": [{"path": "core/", "type": "directory", "required": True,
                         "exclude_children": []}]}

TERM = "Widgetron"
CC_TERM, ZC_TERM = "cc-[0-9][0-9]", "zc-[0-9][0-9]"
CC_HOST, ZC_HOST = "cc-" + "05", "zc-" + "07"
CLEAN = "CLEAN: No domain terms found in framework files."


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in GATE_FILES:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    _write(root, "core/config/domain-term-blocklist.txt", f"# synthetic\n{TERM}\n")
    _write(root, "core/config/seed-manifest.yaml", json.dumps(MANIFEST))
    return root


def _gate(root: Path, *flags: str):
    r = subprocess.run([BASH, str(root / "core" / "scripts" / "domain-leak-check.sh"), *flags],
                       capture_output=True, text=True, timeout=300)
    return r.returncode, r.stdout, r.stderr


def _hits(out: str, term: str, where: str) -> int:
    """The count on the `LEAK: '<term>' -- N hit(s) in <where>/` line; 0 when it has none."""
    m = re.search(rf"LEAK: '{re.escape(term)}' — (\d+) hit\(s\) in {re.escape(where)}/", out)
    return int(m.group(1)) if m else 0


def _flag_hits(root: Path, term: str, where: str) -> int:
    return _hits(_gate(root, "--hostnames")[1], term, where)


# The copied gate scripts are real framework files, and one of them still carries a hostname in
# its docstring (that backlog is what the flag exists to count). So every count below is taken
# against a baseline measured on the unplanted project: planting must add exactly what it plants.

# --- (a) default unchanged ---------------------------------------------------------------
def test_default_run_does_not_count_a_planted_hostname(project):
    _write(project, "core/config/note.md", f"measured on {CC_HOST}\n")
    rc, out, err = _gate(project)
    assert rc == 0, out + err
    assert out.strip().splitlines()[-1] == CLEAN


# --- (b) the class counts, as whole words only -------------------------------------------
def test_flag_counts_a_planted_hostname_in_the_first_series(project):
    base = _flag_hits(project, CC_TERM, "core/config")
    _write(project, "core/config/note.md", f"measured on {CC_HOST}\n")
    rc, out, err = _gate(project, "--hostnames")
    assert rc == 1, out + err
    assert _hits(out, CC_TERM, "core/config") == base + 1, out


def test_flag_counts_a_planted_hostname_in_the_second_series(project):
    base = _flag_hits(project, ZC_TERM, "core/scripts")
    _write(project, "core/scripts/probe.sh", f"# seen on {ZC_HOST}\n")
    rc, out, err = _gate(project, "--hostnames")
    assert rc == 1, out + err
    assert _hits(out, ZC_TERM, "core/scripts") == base + 1, out


def test_flag_counts_whole_words_only(project):
    """Negative controls for the grep -w semantics: none of the near-misses is a box hostname.
    One genuine hostname rides along, so a flag that counted nothing could not pass."""
    base = (_flag_hits(project, CC_TERM, "core/config"), _flag_hits(project, ZC_TERM, "core/config"))
    _write(project, "core/config/near-misses.md",
           f"x{CC_HOST} {CC_HOST}0 cc-5 cc-NN {ZC_HOST}s zc_07\n")
    _write(project, "core/config/genuine.md", f"measured on {CC_HOST}\n")
    out = _gate(project, "--hostnames")[1]
    assert (_hits(out, CC_TERM, "core/config"), _hits(out, ZC_TERM, "core/config")) == (base[0] + 1, base[1]), out


# --- (c) same exemptions as every other term ----------------------------------------------
def test_flag_skips_test_files_and_marker_files(project):
    """Three files, one hostname each: only the plain one may count (base + 1). Counting
    all three means an exemption broke; counting none means the flag did."""
    base = _flag_hits(project, CC_TERM, "core/scripts")
    _write(project, "core/scripts/test_fixture.py", f"HOST = '{CC_HOST}'\n")
    _write(project, "core/scripts/functional.py",
           f"# domain-leak-exempt: the hostname is functional here\nHOST = '{CC_HOST}'\n")
    _write(project, "core/scripts/plain.py", f"HOST = '{CC_HOST}'\n")
    out = _gate(project, "--hostnames")[1]
    assert _hits(out, CC_TERM, "core/scripts") == base + 1, out


# --- the term stream stays one term per line ---------------------------------------------
def test_flag_keeps_the_last_blocklist_term_apart_from_the_class_terms(project):
    """On the fallback path the blocklist is `cat`ed raw. Its last line has no newline
    here, so a class term appended without a leading newline would fuse with it and
    neither would match."""
    (project / "core" / "scripts" / "_domain_terms.py").unlink()
    (project / "core" / "config" / "domain-term-blocklist.txt").write_text(TERM, encoding="utf-8")
    _write(project, "core/config/term-note.md", f"mentions {TERM}\n")
    _write(project, "core/config/host-note.md", f"measured on {CC_HOST}\n")
    rc, out, err = _gate(project, "--hostnames")
    assert rc == 1, out + err
    assert f"LEAK: '{TERM}'" in out
    assert f"LEAK: '{CC_TERM}'" in out


# --- (d) --hostnames-only: the measurement form the ratchet reads --------------------------
MEASURED = f"MEASURED: hostname patterns only: {CC_TERM} {ZC_TERM}"
GATE_LOG_STUB = '#!/usr/bin/env bash\necho "$@" >> "$(dirname "$0")/firings.log"\n'
HOSTNAME_RX = re.compile(r"\b(?:cc|zc)-[0-9][0-9]\b")


def _firings(root: Path) -> str:
    log = root / "core" / "scripts" / "firings.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def _scrub_hostnames(root: Path) -> None:
    """Rewrite the hostnames out of the copied gate files, so the project holds none."""
    for p in (root / "core" / "scripts").iterdir():
        if p.is_file() and p.suffix in {".py", ".sh"}:
            p.write_text(HOSTNAME_RX.sub("a-box", p.read_text(encoding="utf-8")), encoding="utf-8")


def test_hostnames_only_counts_the_class_and_names_its_patterns(project):
    base = _hits(_gate(project, "--hostnames-only")[1], CC_TERM, "core/config")
    _write(project, "core/config/note.md", f"measured on {CC_HOST}\n")
    rc, out, err = _gate(project, "--hostnames-only")
    assert rc == 1, out + err
    assert _hits(out, CC_TERM, "core/config") == base + 1, out
    assert MEASURED in out.splitlines()


def test_only_the_measurement_form_prints_a_measured_line(project):
    """The line is how a caller tells this run from one made by a gate that ignored the flag,
    so no other run may print it."""
    for flags in ((), ("--hostnames",)):
        assert "MEASURED:" not in _gate(project, *flags)[1]


def test_hostnames_only_leaves_the_blocklist_terms_alone(project):
    _write(project, "core/config/term-note.md", f"mentions {TERM}\n")
    assert f"LEAK: '{TERM}'" in _gate(project, "--hostnames")[1], "control: a run that scans terms sees the plant"
    assert f"LEAK: '{TERM}'" not in _gate(project, "--hostnames-only")[1]


def test_hostnames_only_skips_the_marker_misplacement_audit(project):
    """The audit has two call sites (SKILL.md files, convention files); plant one for each."""
    marker = "<!-- domain-leak-exempt: teaches by example -->\nbody\n"
    _write(project, "core/config/conventions/teaching.md", marker)
    _write(project, ".claude/skills/demo/SKILL.md", marker)
    full = _gate(project, "--hostnames")[1]
    assert "MARKER MISPLACED: core/config/conventions/teaching.md" in full, "control"
    assert "MARKER MISPLACED: .claude/skills/demo/SKILL.md" in full, "control"
    assert "MARKER MISPLACED" not in _gate(project, "--hostnames-only")[1]


def test_hostnames_only_writes_no_gate_firings_for_a_hit(project):
    """The patterns are not blocklist terms: a block firing under them would read to the
    retirement evaluator as a blocklist entry catching a leak."""
    _write(project, "core/scripts/gate-log.sh", GATE_LOG_STUB)
    _write(project, "core/config/note.md", f"measured on {CC_HOST}\n")
    _gate(project, "--hostnames-only")
    assert _firings(project) == ""
    _gate(project, "--hostnames")
    assert "domain-leak-check block" in _firings(project), "control: the stub records a normal run's firing"


def test_hostnames_only_writes_no_gate_firings_for_a_clean_run(project):
    _scrub_hostnames(project)
    _write(project, "core/scripts/gate-log.sh", GATE_LOG_STUB)
    rc, out, err = _gate(project, "--hostnames-only")
    assert rc == 0 and out.strip().splitlines()[-1] == CLEAN, out + err
    assert _firings(project) == ""
    rc, out, err = _gate(project, "--hostnames")
    assert rc == 0, out + err
    assert "domain-leak-check noop" in _firings(project), "control: a clean full run records its noop"
