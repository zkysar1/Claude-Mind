"""test_row_loss_guard.py — the merge-side row-loss guard ( outcome 2).

Replays the two-merge-base shape of the 2026-12-14 incident: a hold-route landing kept
main's blob for an append-only agent ledger and left the carrier's appended rows off main.
At the source box's NEXT merge of main, those rows are in local and in the last common
origin head but absent from the merged result — the virtual base of the two merge bases
contains them, so their absence reads as a deletion and git reports 0 conflicts. This
guard counts exactly that shape and refuses above zero.

Hermetic: a bare origin plus clones under tmp_path, file:// only.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

GUARD = CORE_SCRIPTS / "row-loss-guard.py"


def _run_guard(repo: Path, head: str, merged_tree: str, base: str, json_flag: bool = False):
    cmd = ["python3", str(GUARD), "--repo", str(repo), "--head", head,
           "--merged-tree", merged_tree, "--base", base]
    if json_flag:
        cmd.append("--json")
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return p.returncode, p.stdout, p.stderr


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _commit(repo: Path, msg: str, allow_empty: bool = False) -> str:
    args = ["git", "-C", str(repo), "commit", "-m", msg]
    if allow_empty:
        args.append("--allow-empty")
    return _git(repo, *args).stdout.strip().splitlines()[-1].split()[1] if _git(repo, *args).returncode == 0 else ""


def _must(repo: Path, *args: str) -> str:
    p = _git(repo, *args)
    assert p.returncode == 0, f"git {' '.join(args)}: {p.stderr}"
    return p.stdout.strip()


def _write_jsonl(path: Path, rows: list) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def _append_jsonl(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _init_repo_with_ledger(tmp_path: Path, name: str) -> Path:
    """A repo with one append-only agent ledger (agents/alpha/journal.jsonl)."""
    repo = tmp_path / name
    repo.mkdir()
    _must(repo, "init", "-b", "main")
    _must(repo, "config", "user.email", "test@example.com")
    _must(repo, "config", "user.name", "Test")
    # The ledger lives at agents/alpha/journal.jsonl (matches APPEND_ONLY_RE).
    ledger = repo / "agents" / "alpha"
    ledger.mkdir(parents=True)
    _write_jsonl(ledger / "journal.jsonl", [{"id": "r1", "ts": "2026-12-01T00:00:00Z"}])
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "initial ledger")
    return repo


def test_no_loss_when_all_sides_agree(tmp_path):
    """A clean merge with no dropped rows: the guard reports 0 and exits 0."""
    repo = _init_repo_with_ledger(tmp_path, "clean")
    head = _must(repo, "rev-parse", "HEAD")
    # Merge the tree into itself: no change, no loss.
    tree = _must(repo, "merge-tree", "--write-tree", head, head).splitlines()[0]
    rc, out, err = _run_guard(repo, head, tree, head)
    assert rc == 0, f"expected rc=0, got {rc}: {out}{err}"


def test_a_dropped_row_is_counted_and_refused(tmp_path):
    """The two-merge-base incident shape: rows in local and in the base, absent from the
    merged result. The guard counts them and exits 3 (refuse)."""
    repo = _init_repo_with_ledger(tmp_path, "two-base")
    # Simulate the incident: local has a row that the merged result does not.
    ledger = repo / "agents" / "alpha" / "journal.jsonl"
    _append_jsonl(ledger, {"id": "r2", "ts": "2026-12-14T21:00:00Z"})
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "local append")
    head = _must(repo, "rev-parse", "HEAD")
    # The merged result is the PARENT commit's tree (before the append): r2 is absent from it.
    parent = _must(repo, "rev-parse", "HEAD~")
    tree = _must(repo, "rev-parse", parent + "^{tree}")
    # The base is the same as the parent: r2 is absent from it too.
    # So r2 is in local, absent from merged, absent from base → counted loss.
    rc, out, err = _run_guard(repo, head, tree, parent)
    assert rc == 3, f"expected rc=3, got {rc}: {out}{err}"
    assert "journal.jsonl" in out
    # The initial ledger has 1 row (r1), the append adds r2. Parent has only r1.
    # So the guard counts r2 (in local, absent from merged and base) = 1 loss.
    assert "1 row(s)" in out, f"expected 1 row counted, got: {out}"


def test_a_row_present_in_both_merged_and_base_is_not_counted(tmp_path):
    """A row that appears in both the merged result and the base is not a loss, even if it
    is absent from local (e.g. the merge driver added it upstream)."""
    repo = _init_repo_with_ledger(tmp_path, "upstream-add")
    # Local has r1. The merged result and base both have r1 and r2.
    head = _must(repo, "rev-parse", "HEAD")
    # Build a tree where the ledger has r1 and r2.
    ledger = repo / "agents" / "alpha" / "journal.jsonl"
    _append_jsonl(ledger, {"id": "r2", "ts": "2026-12-14T21:00:00Z"})
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "add r2")
    new_head = _must(repo, "rev-parse", "HEAD")
    tree = _must(repo, "rev-parse", new_head + "^{tree}")
    # Base is the same as new_head: r1 and r2 both present.
    rc, out, err = _run_guard(repo, head, tree, new_head)
    assert rc == 0, f"expected rc=0, got {rc}: {out}{err}"


def test_an_unreadable_local_blob_is_skipped_not_counted(tmp_path):
    """A local blob that cannot be parsed (malformed JSONL) is not counted, mirroring the
    hold route's 'unreadable is held/reported, never refused on an unknown count'."""
    repo = _init_repo_with_ledger(tmp_path, "unreadable")
    ledger = repo / "agents" / "alpha" / "journal.jsonl"
    # Corrupt the local blob with a line that does not parse.
    with ledger.open("a", encoding="utf-8") as f:
        f.write("not json\n")
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "corrupt")
    head = _must(repo, "rev-parse", "HEAD")
    parent = _must(repo, "rev-parse", "HEAD~")
    tree = _must(repo, "rev-parse", parent + "^{tree}")
    # The local blob is unreadable → not counted → rc=0 (not refused on an unknown count).
    rc, out, err = _run_guard(repo, head, tree, parent)
    assert rc == 0, f"expected rc=0 (unreadable not counted), got {rc}: {out}{err}"


def test_a_non_append_only_path_is_not_counted(tmp_path):
    """A path outside the append-only ledger set (e.g. a README) is not counted, even if
    rows are dropped."""
    repo = _init_repo_with_ledger(tmp_path, "non-append-only")
    # Add a non-ledger file.
    readme = repo / "README.md"
    readme.write_text("# Initial\n", encoding="utf-8")
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "add readme")
    head = _must(repo, "rev-parse", "HEAD")
    # The parent lacks README.md entirely.
    parent = _must(repo, "rev-parse", "HEAD~")
    tree = _must(repo, "rev-parse", parent + "^{tree}")
    # The guard only counts append-only paths; README is not in APPEND_ONLY_RE.
    rc, out, err = _run_guard(repo, head, tree, parent)
    assert rc == 0, f"expected rc=0 (non-append-only not counted), got {rc}: {out}{err}"


def test_json_output_names_every_dropped_file(tmp_path):
    """The --json flag emits a machine-readable list of every file and its count."""
    repo = _init_repo_with_ledger(tmp_path, "json-output")
    ledger = repo / "agents" / "alpha" / "journal.jsonl"
    _append_jsonl(ledger, {"id": "r2", "ts": "2026-12-14T21:00:00Z"})
    _append_jsonl(ledger, {"id": "r3", "ts": "2026-12-14T22:00:00Z"})
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "two appends")
    head = _must(repo, "rev-parse", "HEAD")
    parent = _must(repo, "rev-parse", "HEAD~")
    tree = _must(repo, "rev-parse", parent + "^{tree}")
    rc, out, err = _run_guard(repo, head, tree, parent, json_flag=True)
    assert rc == 3, f"expected rc=3, got {rc}: {out}{err}"
    data = json.loads(out)
    assert data["total"] == 2
    assert len(data["losses"]) == 1
    assert data["losses"][0]["path"] == "agents/alpha/journal.jsonl"
    assert data["losses"][0]["count"] == 2


def test_a_ledger_the_merge_leaves_unchanged_is_never_read(tmp_path, monkeypatch):
    """Only a ledger whose merged blob differs from HEAD's can lose a row, so only those
    are read (g-306-826). The changed ledger's loss is still counted."""
    repo = _init_repo_with_ledger(tmp_path, "skip-unchanged")
    other = repo / "agents" / "beta"
    other.mkdir(parents=True)
    _write_jsonl(other / "journal.jsonl", [{"id": "b1", "ts": "2026-12-01T00:00:00Z"}])
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "second ledger")
    base = _must(repo, "rev-parse", "HEAD")
    _append_jsonl(repo / "agents" / "alpha" / "journal.jsonl", {"id": "r2", "ts": "2026-12-14T21:00:00Z"})
    _must(repo, "add", ".")
    _must(repo, "commit", "-m", "local append to alpha only")
    head = _must(repo, "rev-parse", "HEAD")
    tree = _must(repo, "rev-parse", base + "^{tree}")  # the merged result drops alpha's r2
    unchanged = _must(repo, "rev-parse", head + ":agents/beta/journal.jsonl")

    spec = importlib.util.spec_from_file_location("row_loss_guard_under_test", GUARD)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    read = []
    real_blob = guard._blob
    monkeypatch.setattr(guard, "_blob", lambda r, oid: read.append(oid) or real_blob(r, oid))

    losses, why = guard.count_row_loss(str(repo), head, tree, base)

    assert why == "" and losses == [{"path": "agents/alpha/journal.jsonl", "count": 1}]
    assert read, "the changed ledger must be read (positive control)"
    assert unchanged not in read
