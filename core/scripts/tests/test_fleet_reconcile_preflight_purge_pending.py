"""fleet-reconcile-preflight.sh reports an unrun registered history purge, read-only ().

Reuses the throwaway origin of test_history_purge_check: origin main lists a purge of a big
path. A clone that has not run that purge holds the old commits, so the preflight prints
history_purge_pending true and names the registry row; after history-purge-check.sh migrates
the clone it reads false. Every false reading has a true reading on the same fixture.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_git_history_purge import BIG, _bash, _bash_path  # noqa: E402
from test_history_purge_check import CHECK, _check, _purge_origin, fx  # noqa: E402,F401

REPO = Path(__file__).resolve().parents[3]
PREFLIGHT = REPO / "core" / "scripts" / "fleet-reconcile-preflight.sh"


def _preflight(box, repo):
    p = subprocess.run([_bash(), _bash_path(PREFLIGHT), "--no-fetch", "--repo", _bash_path(repo)],
                       capture_output=True, text=True, env=box.env)
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout)


def _state(box, repo):
    return (box.out(repo, "for-each-ref"), box.out(repo, "rev-parse", "HEAD"),
            box.out(repo, "status", "--porcelain"), box.out(repo, "count-objects"))


def test_a_purge_listed_ahead_of_the_remote_reads_false_and_the_base_count_is_one(fx):
    clone = fx.clone(fx.origin, "clone")
    got = _preflight(fx, clone)
    assert got["history_purge_pending"] is False and got["history_purge_rows"] == []
    assert got["history_purge_route"] is None and got["merge_base_count"] == 1


def test_an_unrun_purge_reads_true_names_the_row_and_changes_nothing(fx):
    clone = fx.clone(fx.origin, "clone")
    _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    before = _state(fx, clone)
    got = _preflight(fx, clone)
    assert got["history_purge_pending"] is True
    assert got["history_purge_rows"] == [{"commit": fx.bad, "paths": [BIG]}]
    assert "history-purge-check.sh" in got["history_purge_route"]
    assert got["merge_base_count"] == 1 and isinstance(got["merge_base_count"], int)
    assert _state(fx, clone) == before, "the preflight is read-only"
    assert (clone / BIG).exists()


def test_the_field_reads_false_once_the_check_script_has_migrated_the_clone(fx):
    clone = fx.clone(fx.origin, "clone")
    _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    assert _preflight(fx, clone)["history_purge_pending"] is True
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "migrated" in out, out + err
    got = _preflight(fx, clone)
    assert got["history_purge_pending"] is False and got["history_purge_rows"] == []
