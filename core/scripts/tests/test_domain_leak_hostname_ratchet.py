"""Pins core/scripts/domain-leak-hostname-ratchet.py ( U2): the verdict transitions,
the persist-failure contract, the vacuous-run guard, and the reader of the gate's output.

THREE THINGS ARE PINNED, AND THEY FAIL DIFFERENTLY.

  * VERDICTS (main, with `measure` stubbed). What the ratchet does with a number: seed it, hold
    it, refuse to raise it, lower it. The assertions are on the baselines FILE, not only on the
    verdict string.
  * THE VACUOUS-RUN GUARD (parse / measure). A ratchet only shrinks, so one blind run that
    seeded a low value would pin the floor under every honest reading afterwards. Each way the
    gate can fail to vouch for its own reading has a test, and each has a POSITIVE CONTROL: the
    same shape with the evidence present is accepted, so a guard that refuses everything cannot
    pass.
  * THE CONTRACT WITH THE REAL GATE (test_the_ratchet_reads_what_the_real_gate_prints). The
    ratchet reads a text report; a change to the gate's print format must break a test here
    instead of turning every later reading into a quiet zero.

Hermetic: nothing here reads or writes the shared baselines file or the real tree. The real-gate
test runs a COPY of the gate inside a tmp project. Every hostname below is assembled from parts,
so this file adds none to the count it is a regression test for.
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

GATE_FILES = ("domain-leak-check.sh", "_domain_leak_marker.py", "_seed_engine.py",
              "_seed_local_overlay.py", "_seed_transforms.py", "_exec_bits.py",
              "_peer_registry.py", "_domain_terms.py", "_python_launcher.sh")
MANIFEST = {"version": 1, "min_skill_version": 1, "max_skill_version": 1,
            "include": [{"path": "core/", "type": "directory", "required": True,
                         "exclude_children": []}]}
CC_TERM, ZC_TERM = "cc-[0-9][0-9]", "zc-[0-9][0-9]"
CC_HOST, ZC_HOST = "cc-" + "05", "zc-" + "07"


def _load():
    spec = importlib.util.spec_from_file_location(
        "domain_leak_hostname_ratchet", CORE_SCRIPTS / "domain-leak-hostname-ratchet.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def hn():
    return _load()


# --- synthetic gate output -------------------------------------------------------------------
def _gate_out(hn, blocks=(), *, measured="default", shipped=3866, clean=False):
    """Text shaped like `domain-leak-check.sh --hostnames-only --verbose` stdout.

    `blocks` is [(term, [hit line, ...]), ...]; `measured` / `shipped` of None leave that line
    out, which is how a test builds the output of a gate that did not vouch for its reading."""
    if measured == "default":
        measured = " ".join(hn.PATTERNS)
    out: list[str] = []
    for term, hits in blocks:
        out.append("=== Term: '%s' ===" % term)
        out.extend(hits)
        out.append("")
    if measured is not None:
        out.append("MEASURED: hostname patterns only: %s" % measured)
    if shipped is not None:
        out.append("SCOPE: the seed ships %s files; no hit fell outside it." % shipped)
    if clean:
        out.append("CLEAN: No domain terms found in framework files.")
    else:
        out += ["", "Run with --verbose for full details."]
    return "\n".join(out) + "\n"


def _hit(where, name, n=1):
    return "/proj/%s/%s:%d:seen on a box" % (where, name, n)


def _two_series(hn):
    """Four hit lines in three files: three in the first series, one in the second."""
    return [
        (hn.PATTERNS[0], [_hit("core/scripts", "a.py", 3), _hit("core/scripts", "a.py", 9),
                          _hit("core/config", "b.md")]),
        (hn.PATTERNS[1], [_hit(".claude/skills", "c.md", 2)]),
    ]


# --- the reader of the gate's output ---------------------------------------------------------
def test_parse_counts_hit_lines_files_series_and_directories(hn):
    got = hn.parse(_gate_out(hn, _two_series(hn)))
    assert got["hit_lines"] == 4
    assert got["files"] == 3, "a.py is hit twice and is one file"
    assert got["by_series"] == {"cc": 3, "zc": 1}
    assert got["by_dir"] == {"core/scripts": 2, ".claude/skills": 1, "core/config": 1}
    assert got["shipped_files"] == 3866
    assert got["clean"] is False


def test_parse_counts_a_header_that_repeats_for_each_directory(hn):
    """The gate prints one block per (term, directory), so one term's header appears up to six
    times; the counts of its blocks add up."""
    blocks = [(hn.PATTERNS[0], [_hit("core/scripts", "a.py")]),
              (hn.PATTERNS[0], [_hit("core/config", "b.md")])]
    got = hn.parse(_gate_out(hn, blocks))
    assert got["hit_lines"] == 2 and got["by_series"] == {"cc": 2}


def test_parse_counts_a_line_that_matches_both_series_once_per_series(hn):
    same = _hit("core/config", "both.md", 4)
    got = hn.parse(_gate_out(hn, [(hn.PATTERNS[0], [same]), (hn.PATTERNS[1], [same])]))
    assert got["hit_lines"] == 2 and got["files"] == 1


def test_parse_reads_a_clean_report_as_a_real_zero(hn):
    got = hn.parse(_gate_out(hn, clean=True))
    assert got["hit_lines"] == 0 and got["clean"] is True and got["shipped_files"] == 3866


def test_parse_tolerates_crlf_line_ends(hn):
    got = hn.parse(_gate_out(hn, _two_series(hn)).replace("\n", "\r\n"))
    assert got["hit_lines"] == 4 and got["shipped_files"] == 3866


@pytest.mark.parametrize("what, build", [
    # A gate that never heard of --hostnames-only ignores it and prints a clean zero.
    ("ignored --hostnames-only", lambda hn: _gate_out(hn, clean=True, measured=None)),
    ("a different pattern set", lambda hn: _gate_out(hn, clean=True, measured="cc-[0-9][0-9]")),
    ("a third series", lambda hn: _gate_out(hn, clean=True,
                                             measured=" ".join(hn.PATTERNS) + " ec2-[0-9][0-9]")),
    # An unscoped run counts files the seed does not ship, which is another population.
    ("no SCOPE line", lambda hn: _gate_out(hn, clean=True, shipped=None)),
    ("an empty include-set", lambda hn: _gate_out(hn, clean=True, shipped=0)),
    ("a hit line without the path:line: shape",
     lambda hn: _gate_out(hn, [(hn.PATTERNS[0], ["not a grep hit"])])),
    ("a term this key does not count",
     lambda hn: _gate_out(hn, [("Widgetron", [_hit("core/config", "a.md")])])),
])
def test_parse_refuses_a_reading_the_gate_did_not_vouch_for(hn, what, build):
    with pytest.raises(hn.HostnameVoid):
        hn.parse(build(hn))
    # POSITIVE CONTROL: the same report with its evidence present is accepted. Without it this
    # test passes against a parse() that refuses everything.
    assert hn.parse(_gate_out(hn, clean=True))["hit_lines"] == 0


# --- measure: the gate's exit code and consistency --------------------------------------------
def _stub_gate(hn, monkeypatch, rc, out, err=""):
    monkeypatch.setattr(hn, "run_gate", lambda root=None: (rc, out, err))
    monkeypatch.setattr(hn, "provenance", lambda root=None: {"head": "abc1234", "dirty": 0,
                                                              "untracked": 0})


def test_measure_returns_the_counts_and_the_tree(hn, monkeypatch):
    _stub_gate(hn, monkeypatch, 1, _gate_out(hn, _two_series(hn)))
    counts, prov = hn.measure()
    assert counts["hit_lines"] == 4 and prov == {"head": "abc1234", "dirty": 0, "untracked": 0}


def test_measure_accepts_a_clean_gate_as_a_zero(hn, monkeypatch):
    _stub_gate(hn, monkeypatch, 0, _gate_out(hn, clean=True))
    counts, _ = hn.measure()
    assert counts["hit_lines"] == 0


@pytest.mark.parametrize("what, rc, build", [
    ("an exit code that is neither clean nor leaks", 2, lambda hn: "ERROR: Blocklist not found\n"),
    # These reports are well-formed, so only the exit code can refuse them.
    ("a well-formed leak report under exit 2", 2, lambda hn: _gate_out(hn, _two_series(hn))),
    ("a well-formed leak report from a killed run", 137, lambda hn: _gate_out(hn, _two_series(hn))),
    ("a clean report under exit 2", 2, lambda hn: _gate_out(hn, clean=True)),
    ("exit 0 over hit lines", 0, lambda hn: _gate_out(hn, _two_series(hn))),
    ("exit 0 with no CLEAN line", 0, lambda hn: _gate_out(hn, clean=False)),
    ("exit 1 with no hit line it can read", 1, lambda hn: _gate_out(hn, clean=False)),
])
def test_measure_refuses_an_inconsistent_gate(hn, monkeypatch, what, rc, build):
    _stub_gate(hn, monkeypatch, rc, build(hn))
    with pytest.raises(hn.HostnameVoid):
        hn.measure()
    # POSITIVE CONTROL: consistent reports of both kinds are accepted.
    _stub_gate(hn, monkeypatch, 1, _gate_out(hn, _two_series(hn)))
    assert hn.measure()[0]["hit_lines"] == 4
    _stub_gate(hn, monkeypatch, 0, _gate_out(hn, clean=True))
    assert hn.measure()[0]["hit_lines"] == 0


def test_run_gate_turns_a_launch_failure_into_a_void(hn, monkeypatch):
    def _boom(*a, **k):
        raise OSError("simulated: bash is not available")
    monkeypatch.setattr(hn.subprocess, "run", _boom)
    with pytest.raises(hn.HostnameVoid):
        hn.run_gate()


def test_run_gate_turns_a_timeout_into_a_void(hn, monkeypatch):
    def _slow(*a, **k):
        raise subprocess.TimeoutExpired(cmd="gate", timeout=1)
    monkeypatch.setattr(hn.subprocess, "run", _slow)
    with pytest.raises(hn.HostnameVoid):
        hn.run_gate()


# --- verdicts ---------------------------------------------------------------------------------
def _measured(hn, hit_lines=1767, head="abc1234", dirty=0, untracked=0):
    """A (counts, provenance) pair shaped exactly like measure() returns."""
    counts = {"hit_lines": hit_lines, "files": 514, "shipped_files": 3866, "clean": False,
              "by_series": {"cc": hit_lines - 99, "zc": 99},
              "by_dir": {"core/scripts": hit_lines - 600, "core/config": 600}}
    return counts, {"head": head, "dirty": dirty, "untracked": untracked}


def _run(hn, monkeypatch, capsys, tmp_path, measure, prior=None, argv=("--json",)):
    """Run main() against a temp baselines file; return (result or text, on_disk)."""
    baselines = tmp_path / "audit-baselines.yaml"
    if prior is not None:
        baselines.write_text(yaml.safe_dump({hn.KEY: {"baseline": prior}}), encoding="utf-8")
    monkeypatch.setattr(hn, "BASELINES_PATH", baselines)
    monkeypatch.setattr(hn, "measure", measure)
    monkeypatch.setattr(sys, "argv", ["domain-leak-hostname-ratchet.py", *argv])
    rc = hn.main()
    assert rc == 0, "advisory ratchet must exit 0 without the hard gate"
    out = capsys.readouterr().out
    result = json.loads(out) if "--json" in argv else out
    on_disk = yaml.safe_load(baselines.read_text(encoding="utf-8")) if baselines.exists() else None
    return result, on_disk


def test_seeded_when_no_prior_baseline_and_the_row_names_the_tree(hn, monkeypatch, capsys, tmp_path):
    result, on_disk = _run(hn, monkeypatch, capsys, tmp_path,
                           lambda: _measured(hn, head="deadbee", dirty=2, untracked=3))
    assert result["verdict"] == "seeded"
    assert result["baseline"] == 1767
    entry = on_disk[hn.KEY]
    assert entry["baseline"] == 1767 and entry["last_verdict"] == "seeded"
    assert entry["scope"] == hn.SCOPE
    row = entry["history"][-1]
    assert row["drift_total"] == 1767 and row["hostname"]
    bd = row["breakdown"]
    assert (bd["head"], bd["dirty"], bd["untracked"]) == ("deadbee", 2, 3)
    assert bd["hit_lines"] == 1767 and bd["files"] == 514 and bd["shipped_files"] == 3866
    assert bd["by_series"] == {"cc": 1668, "zc": 99}
    assert bd["by_dir"] == {"core/scripts": 1167, "core/config": 600}
    # An output line names no goal: a tracking-goal id in tool output tells every later reader
    # the defect is covered, and keeps telling them after that goal closes (guard-3263).
    assert not re.search(r"\bg-\d+-\d+\b", result["message"])


def test_the_scope_names_the_patterns_so_a_changed_predicate_is_visible(hn):
    for term in hn.PATTERNS:
        assert term in hn.SCOPE
    assert "--hostnames-only" in hn.SCOPE


def test_stable_when_unchanged(hn, monkeypatch, capsys, tmp_path):
    result, _ = _run(hn, monkeypatch, capsys, tmp_path, lambda: _measured(hn), prior=1767)
    assert result["verdict"] == "stable"
    assert result["baseline"] == 1767


def test_regressed_never_raises_the_baseline(hn, monkeypatch, capsys, tmp_path):
    """A new hostname must WARN without moving the floor (guard-7161: the MIN merge reverts a
    raised baseline and every peer then reads a false REGRESSED)."""
    result, on_disk = _run(hn, monkeypatch, capsys, tmp_path,
                           lambda: _measured(hn, hit_lines=1770), prior=1767)
    assert result["verdict"] == "regressed"
    assert result["current"]["hit_lines"] == 1770
    assert result["baseline"] == 1767, "baseline must NOT be raised on regression"
    assert on_disk[hn.KEY]["baseline"] == 1767
    assert "+3" in result["message"] and "--hostnames-only --verbose" in result["message"]


def test_a_regression_read_on_a_dirty_tree_says_so(hn, monkeypatch, capsys, tmp_path):
    result, _ = _run(hn, monkeypatch, capsys, tmp_path,
                     lambda: _measured(hn, hit_lines=1768, dirty=4, untracked=1), prior=1767)
    assert result["verdict"] == "regressed"
    assert "4 modified and 1 untracked" in result["message"]


def test_ratcheted_lowers_the_baseline(hn, monkeypatch, capsys, tmp_path):
    result, on_disk = _run(hn, monkeypatch, capsys, tmp_path,
                           lambda: _measured(hn, hit_lines=1700), prior=1767)
    assert result["verdict"] == "ratcheted"
    assert result["baseline"] == 1700
    assert on_disk[hn.KEY]["baseline"] == 1700


def test_a_clean_tree_is_a_valid_zero_and_ratchets_to_it(hn, monkeypatch, capsys, tmp_path):
    result, on_disk = _run(hn, monkeypatch, capsys, tmp_path,
                           lambda: _measured(hn, hit_lines=0), prior=3)
    assert result["verdict"] == "ratcheted" and result["baseline"] == 0
    assert on_disk[hn.KEY]["baseline"] == 0


def test_text_output_carries_the_verdict_word_the_battery_classifies_on(hn, monkeypatch, capsys, tmp_path):
    """guard-6605: every ratchet exits 0 even on REGRESSED, so the battery reads this text."""
    text, _ = _run(hn, monkeypatch, capsys, tmp_path, lambda: _measured(hn, hit_lines=1770),
                   prior=1767, argv=())
    assert text.startswith("[domain-leak-hostname-ratchet] REGRESSED: ")
    assert "since last reading: no earlier reading from this box" in text, "no prior row exists yet"
    fresh = tmp_path / "fresh"          # a baselines file of its own: the first run wrote tmp_path's
    fresh.mkdir()
    text2, _ = _run(hn, monkeypatch, capsys, fresh, lambda: _measured(hn, hit_lines=1770),
                    prior=None, argv=())
    assert text2.startswith("[domain-leak-hostname-ratchet] SEEDED: ")


def test_the_second_reading_from_a_box_reports_the_change_since_the_first(hn, monkeypatch, capsys, tmp_path):
    _run(hn, monkeypatch, capsys, tmp_path, lambda: _measured(hn, hit_lines=1767), prior=None)
    result, on_disk = _run(hn, monkeypatch, capsys, tmp_path,
                           lambda: _measured(hn, hit_lines=1760), prior=None)
    assert result["since_last_reading"]["state"] == "improved"
    assert result["since_last_reading"]["delta"] == -7
    assert len(on_disk[hn.KEY]["history"]) == 2


# --- the vacuous-run guard, at the CLI --------------------------------------------------------
def test_a_void_reading_is_skipped_and_leaves_the_baseline_file_untouched(hn, monkeypatch, capsys, tmp_path):
    def _void():
        raise hn.HostnameVoid("simulated: the gate printed no MEASURED line")

    baselines = tmp_path / "audit-baselines.yaml"
    baselines.write_text(yaml.safe_dump({hn.KEY: {"baseline": 1767}}), encoding="utf-8")
    before = baselines.read_bytes()
    result, on_disk = _run(hn, monkeypatch, capsys, tmp_path, _void, prior=None)
    assert result["verdict"] == "skipped" and result["baseline"] == 1767
    assert baselines.read_bytes() == before, "a void run modified the baseline file"
    assert on_disk[hn.KEY]["baseline"] == 1767

    # POSITIVE CONTROL: the same run shape with a trustworthy reading does NOT skip.
    result2, _ = _run(hn, monkeypatch, capsys, tmp_path, lambda: _measured(hn), prior=1767)
    assert result2["verdict"] == "stable"


def test_a_void_reading_does_not_seed_when_there_is_no_baseline_yet(hn, monkeypatch, capsys, tmp_path):
    def _void():
        raise hn.HostnameVoid("simulated")

    result, on_disk = _run(hn, monkeypatch, capsys, tmp_path, _void, prior=None)
    assert result["verdict"] == "skipped" and result["baseline"] is None
    assert on_disk is None, "a blind first run must not create the baseline file"


def test_a_void_reading_prints_the_word_the_battery_classifies_on(hn, monkeypatch, capsys, tmp_path):
    def _void():
        raise hn.HostnameVoid("simulated")

    text, _ = _run(hn, monkeypatch, capsys, tmp_path, _void, prior=1767, argv=())
    assert text.startswith("[domain-leak-hostname-ratchet] SKIPPED: ")
    assert "UNTOUCHED at 1767" in text


def test_an_unexpected_failure_exits_2_and_writes_nothing(hn, monkeypatch, capsys, tmp_path):
    def _boom():
        raise RuntimeError("simulated")

    baselines = tmp_path / "audit-baselines.yaml"
    monkeypatch.setattr(hn, "BASELINES_PATH", baselines)
    monkeypatch.setattr(hn, "measure", _boom)
    monkeypatch.setattr(sys, "argv", ["domain-leak-hostname-ratchet.py"])
    assert hn.main() == 2
    assert not baselines.exists()
    assert "hostname measurement failed" in capsys.readouterr().err


def test_failed_persist_reports_error_not_the_computed_verdict(hn, monkeypatch, capsys, tmp_path):
    """ family contract: never claim a write that did not land."""
    def _boom(path, modifier_fn, initial=None, **kw):
        modifier_fn(dict(initial or {}))      # populate `captured` first
        raise OSError("simulated write failure AFTER the modifier ran")

    monkeypatch.setattr(hn, "BASELINES_PATH", tmp_path / "audit-baselines.yaml")
    monkeypatch.setattr(hn, "measure", lambda: _measured(hn))
    monkeypatch.setattr(hn, "locked_modify_yaml", _boom)
    monkeypatch.setattr(sys, "argv", ["domain-leak-hostname-ratchet.py", "--json"])
    assert hn.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "error"
    assert result["baseline"] is None
    assert "did NOT take effect" in result["message"]


def test_the_hard_gate_fails_only_a_regression(hn, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    baselines = tmp_path / "audit-baselines.yaml"
    baselines.write_text(yaml.safe_dump({hn.KEY: {"baseline": 1767}}), encoding="utf-8")
    monkeypatch.setattr(hn, "BASELINES_PATH", baselines)
    monkeypatch.setattr(sys, "argv", ["domain-leak-hostname-ratchet.py", "--json"])
    monkeypatch.setattr(hn, "measure", lambda: _measured(hn, hit_lines=1768))
    assert hn.main() == 1
    capsys.readouterr()
    monkeypatch.setattr(hn, "measure", lambda: _measured(hn, hit_lines=1767))
    assert hn.main() == 0


# --- provenance -------------------------------------------------------------------------------
def _git(root, *args):
    subprocess.run(["git", "-c", "core.hooksPath=", "-c", "commit.gpgsign=false",
                    "-c", "user.email=t@example.com", "-c", "user.name=t", "-C", str(root), *args],
                   check=True, capture_output=True)


def test_provenance_counts_the_untracked_files_the_gate_would_walk(hn, tmp_path):
    """The seed include-set is a directory walk, so an untracked file under a scanned directory
    moves the count and `dirty` (tracked files only) cannot see it."""
    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    (root / "core" / "a.md").write_text("x\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    clean = hn.provenance(root)
    assert clean["dirty"] == 0 and clean["untracked"] == 0 and len(clean["head"]) == 40

    (root / "core" / "a.md").write_text("y\n", encoding="utf-8")
    (root / "core" / "stray.md").write_text("z\n", encoding="utf-8")
    (root / "elsewhere.md").write_text("out of scope\n", encoding="utf-8")
    moved = hn.provenance(root)
    assert moved["dirty"] == 1, "the tracked file that now differs from HEAD"
    assert moved["untracked"] == 1, "the stray file under core/; a file outside the scope roots is not counted"
    assert moved["head"] == clean["head"]


# --- the contract with the real gate ----------------------------------------------------------
def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def project(tmp_path, hn, monkeypatch):
    """A tmp project holding a COPY of the gate, so a run neither scans the real tree nor
    writes real gate telemetry."""
    root = tmp_path / "proj"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in GATE_FILES:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    _write(root, "core/config/domain-term-blocklist.txt", "# synthetic\nWidgetron\n")
    _write(root, "core/config/seed-manifest.yaml", json.dumps(MANIFEST))
    monkeypatch.setattr(hn, "GATE", scripts / "domain-leak-check.sh")
    return root


def test_the_ratchet_reads_what_the_real_gate_prints(hn, project):
    """parse() must accept the real gate's report and count exactly what is planted. The copied
    gate scripts may themselves hold a hostname, so every count is a delta against the
    unplanted project."""
    def read():
        rc, out, err = hn.run_gate(project)
        assert rc in (0, 1), out + err
        return hn.parse(out)

    base = read()
    assert base["shipped_files"] > 0
    _write(project, "core/config/a.md", f"seen on {CC_HOST} and again on {CC_HOST}\n")
    _write(project, "core/scripts/b.sh", f"# {CC_HOST}\n# {ZC_HOST}\n")
    after = read()
    assert after["hit_lines"] == base["hit_lines"] + 3, "a line with two hostnames is one hit line"
    assert after["files"] == base["files"] + 2
    assert after["by_series"].get("cc", 0) == base["by_series"].get("cc", 0) + 2
    assert after["by_series"].get("zc", 0) == base["by_series"].get("zc", 0) + 1
    assert after["by_dir"].get("core/config", 0) == base["by_dir"].get("core/config", 0) + 1
    assert after["by_dir"].get("core/scripts", 0) == base["by_dir"].get("core/scripts", 0) + 2


def test_the_ratchet_does_not_count_what_the_gate_exempts(hn, project):
    """Same exemptions as every other term: a test file and a marker file stay out."""
    def hit_lines():
        return hn.parse(hn.run_gate(project)[1])["hit_lines"]

    base = hit_lines()
    _write(project, "core/scripts/test_fixture.py", f"HOST = '{CC_HOST}'\n")
    _write(project, "core/scripts/functional.py",
           f"# domain-leak-exempt: the hostname is functional here\nHOST = '{CC_HOST}'\n")
    assert hit_lines() == base
    _write(project, "core/scripts/plain.py", f"HOST = '{CC_HOST}'\n")
    assert hit_lines() == base + 1, "POSITIVE CONTROL: the plain file counts"
