"""carrier-remote-split.py: a box pushing to a remote the reducer never reads.

Every case builds a primary bare repo, a secondary bare repo (the mirror) and a
work clone with both as remotes. Nothing touches the real checkout or a network.
CARRIER_SPLIT_SCRIPT points the tests at another copy of the script, so a
mutation proof can run them against a sabotaged copy without editing the file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(os.environ.get("CARRIER_SPLIT_SCRIPT")
              or Path(__file__).resolve().parents[1] / "carrier-remote-split.py")


def _git(cwd, *args):
    p = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t",
                        "-c", "user.email=t@example.invalid", *args],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def _commit(work, name):
    (work / name).write_text(name + "\n")
    _git(work, "add", name)
    _git(work, "commit", "-q", "-m", f"add {name}")
    return _git(work, "rev-parse", "HEAD")


@pytest.fixture
def fleet(tmp_path):
    primary, mirror, work = tmp_path / "primary.git", tmp_path / "mirror.git", tmp_path / "work"
    for bare in (primary, mirror):
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    base = _commit(work, "a.txt")
    _git(work, "remote", "add", "origin", str(primary))
    _git(work, "remote", "add", "mirror", str(mirror))
    for remote in ("origin", "mirror"):  # the mirror copies what the primary holds
        _git(work, "push", "-q", remote, "main",
             f"{base}:refs/hosts/box-a", f"{base}:refs/workers/agent-a/s1")
    return {"work": work, "base": base, "tmp": tmp_path}


def _run(fleet, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--repo", str(fleet["work"]), *args],
                          capture_output=True, text=True, timeout=180)


def test_clean_fleet_exits_0(fleet):
    p = _run(fleet)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "on mirror only: 0" in p.stdout


def test_host_report_on_the_secondary_only_is_a_split(fleet):
    _git(fleet["work"], "push", "-q", "mirror", f"{fleet['base']}:refs/hosts/box-b")
    p = _run(fleet)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "SPLIT: box-b pushes to mirror, not origin" in p.stdout
    assert "box-a" not in p.stdout.split("SPLIT")[1]  # a host on both is not split


def test_secondary_only_carrier_is_unclassified_without_fetch_dir(fleet):
    _git(fleet["work"], "push", "-q", "mirror", f"{fleet['base']}:refs/workers/agent-b/s2")
    p = _run(fleet)
    assert p.returncode == 0, p.stdout + p.stderr  # may be a merged leftover: no alarm
    assert "on mirror only: 1 (unclassified" in p.stdout


def test_merged_leftover_carrier_is_not_a_split(fleet):
    _git(fleet["work"], "push", "-q", "mirror", f"{fleet['base']}:refs/workers/agent-b/s2")
    p = _run(fleet, "--fetch-dir", str(fleet["tmp"] / "scratch.git"))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "1 already on origin/main, 0 NOT" in p.stdout


def test_unmerged_secondary_only_carrier_is_a_split(fleet):
    tip = _commit(fleet["work"], "b.txt")  # never pushed to the primary's main
    _git(fleet["work"], "push", "-q", "mirror", f"{tip}:refs/workers/agent-b/s3")
    p = _run(fleet, "--fetch-dir", str(fleet["tmp"] / "scratch.git"))
    assert p.returncode == 1, p.stdout + p.stderr
    assert f"UNMERGED: agent-b/s3 tip {tip[:12]}" in p.stdout
    assert "1 commit(s) not on origin/main" in p.stdout


def test_the_carrier_the_primary_also_holds_is_never_reported(fleet):
    tip = _commit(fleet["work"], "c.txt")
    for remote in ("origin", "mirror"):  # unmerged, but the reducer can see it
        _git(fleet["work"], "push", "-q", remote, f"{tip}:refs/workers/agent-c/s4")
    p = _run(fleet, "--fetch-dir", str(fleet["tmp"] / "scratch.git"))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "agent-c" not in p.stdout


def test_an_unreadable_secondary_is_rc3_and_its_name_is_not_printed(fleet):
    bogus = fleet["tmp"] / "nowhere.git"
    _git(fleet["work"], "remote", "add", "broken", str(bogus))
    p = _run(fleet)
    assert p.returncode == 3, p.stdout + p.stderr
    assert "READ FAILED" in p.stderr
    assert str(bogus) not in p.stdout + p.stderr


def test_single_remote_is_no_reading_never_a_pass(fleet):
    _git(fleet["work"], "remote", "remove", "mirror")
    p = _run(fleet)
    assert p.returncode == 3, p.stdout + p.stderr  # a box with one remote cannot see a split
    assert "nothing to compare" in p.stderr
    assert json.loads(_run(fleet, "--json").stdout)["verdict"] == "NO_SIGNAL"


def test_json_names_the_split_host(fleet):
    _git(fleet["work"], "push", "-q", "mirror", f"{fleet['base']}:refs/hosts/box-b")
    p = _run(fleet, "--json")
    assert p.returncode == 1
    doc = json.loads(p.stdout)
    assert doc["secondaries"]["mirror"]["hosts_only_here"] == ["box-b"]
    assert doc["errors"] == []
    assert doc["verdict"] == "ALERT"
    assert any("box-b" in line for line in doc["summary"])


def test_json_verdict_is_pass_when_clean_and_no_signal_when_a_read_fails(fleet):
    assert json.loads(_run(fleet, "--json").stdout)["verdict"] == "PASS"
    _git(fleet["work"], "remote", "add", "broken", str(fleet["tmp"] / "nowhere.git"))
    p = _run(fleet, "--json")
    assert p.returncode == 3
    assert json.loads(p.stdout)["verdict"] == "NO_SIGNAL"


def test_an_unknown_remote_is_a_usage_error(fleet):
    p = _run(fleet, "--remote", "no-such-remote")
    assert p.returncode == 2


# --- the same ref on both remotes at another tip (research desk, 2026-12-12) -------
# A host report is one ref per box, rewritten on every push. A box that pushed to the
# primary before its origin moved to the mirror leaves a frozen copy there, so a check
# by ref name alone read every later push to the mirror as already on the primary.

def _switched_box(fleet):
    """box-a and agent-a/s1 sit at base on the primary; on the mirror both moved on
    to a commit no primary ref holds."""
    tip = _commit(fleet["work"], "d.txt")
    _git(fleet["work"], "push", "-q", "-f", "mirror",
         f"{tip}:refs/hosts/box-a", f"{tip}:refs/workers/agent-a/s1")
    return tip


def test_a_box_that_switched_to_the_secondary_is_a_split(fleet):
    tip = _switched_box(fleet)
    p = _run(fleet, "--fetch-dir", str(fleet["tmp"] / "scratch.git"), "--json")
    assert p.returncode == 1, p.stdout + p.stderr
    doc = json.loads(p.stdout)
    row = doc["secondaries"]["mirror"]
    assert doc["verdict"] == "ALERT"
    assert row["hosts_ahead_here"] == ["box-a"]
    assert [u["ref"] for u in row["carriers_only_here_unmerged"]] == ["agent-a/s1"]
    assert row["carriers_only_here_unmerged"][0]["tip"] == tip[:12]


def test_a_switched_box_is_counted_unclassified_without_fetch_dir(fleet):
    _switched_box(fleet)
    p = _run(fleet)
    assert p.returncode == 0, p.stdout + p.stderr  # no tip objects: counted, not judged
    assert "host reports on both remotes at another tip: 1 (unclassified" in p.stdout
    assert "on both at another tip: 1 (unclassified" in p.stdout


def test_a_primary_copy_that_is_newer_is_not_a_split(fleet):
    """Control: the box moved back to the primary, so the mirror holds the older tip."""
    tip = _commit(fleet["work"], "e.txt")
    _git(fleet["work"], "push", "-q", "origin",
         f"{tip}:refs/hosts/box-a", f"{tip}:refs/workers/agent-a/s1")
    p = _run(fleet, "--fetch-dir", str(fleet["tmp"] / "scratch.git"), "--json")
    assert p.returncode == 0, p.stdout + p.stderr
    row = json.loads(p.stdout)["secondaries"]["mirror"]
    assert row.get("hosts_ahead_here", []) == [] and row.get("carriers_only_here_unmerged", []) == []
