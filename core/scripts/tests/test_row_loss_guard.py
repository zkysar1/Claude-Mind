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

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

GUARD = CORE_SCRIPTS / "row-loss-guard.py"


def _run_guard(repo: Path, head: str, merged_tree: str, base: str | None = None,
               json_flag: bool = False, upstream: str | None = None):
    cmd = ["python3", str(GUARD), "--repo", str(repo), "--head", head,
           "--merged-tree", merged_tree]
    if base:
        cmd += ["--base", base]
    if upstream:
        cmd += ["--upstream", upstream]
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


def _count(tmp_path, base, local, merged):
    """The guard's exit code and stdout for one ledger, given its rows on each side."""
    repo = _init_repo_with_ledger(tmp_path, "three-sides")
    shas = []
    for rows in (base, merged, local):
        _write_jsonl(repo / "agents" / "alpha" / "journal.jsonl", rows)
        _must(repo, "commit", "--allow-empty", "-am", "rows")
        shas.append(_must(repo, "rev-parse", "HEAD"))
    base_sha, merged_sha, head = shas
    return _run_guard(repo, head, _must(repo, "rev-parse", merged_sha + "^{tree}"), base_sha)[:2]


def _session(*goals):
    """A journal record: it has no `id`, and every close of its session rewrites it in place."""
    return {"journal_file": "2026/12/2026-12-22.md", "session": 800, "goals_completed": list(goals)}


def test_a_journal_record_the_merge_holds_in_a_newer_version_is_not_a_loss(tmp_path):
    """Two merge bases, measured 2026-12-23: local took the record from the later base, main has
    rewritten it since, and the base git names holds the version before both. The false loss
    kept a checkout 440 commits behind."""
    rc, out = _count(tmp_path, base=[_session("g-1-1")], local=[_session("g-1-1", "g-1-2")],
                     merged=[_session("g-1-1", "g-1-2", "g-1-3")])
    assert rc == 0, out


@pytest.mark.parametrize("merged", [[_session("g-1-1")], [{"id": "r1"}]],
                         ids=["older-version", "session-gone"])
def test_a_journal_record_the_merge_cuts_back_or_drops_is_counted(tmp_path, merged):
    rc, out = _count(tmp_path, base=[{"id": "r1"}], merged=merged,
                     local=[{"id": "r1"}, _session("g-1-1", "g-1-2")])
    assert rc == 3 and "1 row(s)" in out, out


@pytest.mark.parametrize("left, lost", [(2, 0), (1, 0), (0, 2)])
def test_twin_rows_are_a_loss_only_when_no_copy_is_left(tmp_path, left, lost):
    """A union folds two identical rows into one: the row is still there ()."""
    twin = {"ts": "2026-12-14T21:00:00Z", "event": "close"}
    rc, out = _count(tmp_path, base=[{"id": "r1"}], local=[{"id": "r1"}, twin, twin],
                     merged=[{"id": "r1"}] + [twin] * left)
    assert (rc, f"{lost} row(s)" in out) == ((3, True) if lost else (0, False)), out


# --- two merge bases () ------------------------------------------

LEDGER = "agents/alpha/journal.jsonl"
R2 = {"id": "r2", "ts": "2026-12-14T21:00:00Z"}


def _dated(repo: Path, day: int, *args: str) -> str:
    """git with fixed author and committer dates, so which of two merge bases git names is set
    by the test and not by the clock."""
    when = f"2026-12-{day:02d}T00:00:00Z"
    env = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    p = subprocess.run(["git", "-C", str(repo), *args], env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert p.returncode == 0, f"git {' '.join(args)}: {p.stderr}"
    return p.stdout.strip()


def _criss_cross(tmp_path: Path, box_day: int, main_day: int):
    """The box appends r2 (b1), main commits something else (o1), the box merges main (head).
    Any upstream that holds b1 then has two merge bases with head: b1 (has r2) and o1 (lacks it)."""
    repo = _init_repo_with_ledger(tmp_path, "criss-cross")
    _dated(repo, 1, "commit", "--amend", "-q", "--no-edit")  # no parent newer than its child
    _must(repo, "checkout", "-q", "-b", "box")
    _append_jsonl(repo / LEDGER, R2)
    _dated(repo, box_day, "commit", "-qam", "box appends r2")
    b1 = _must(repo, "rev-parse", "HEAD")
    _must(repo, "checkout", "-q", "main")
    (repo / "other.txt").write_text("other\n", encoding="utf-8")
    _must(repo, "add", "other.txt")
    _dated(repo, main_day, "commit", "-qm", "main moves on")
    o1 = _must(repo, "rev-parse", "HEAD")
    _must(repo, "checkout", "-q", "box")
    _dated(repo, 20, "merge", "-q", "--no-ff", "-m", "box merges main", o1)
    return repo, b1, o1, _must(repo, "rev-parse", "HEAD")


def _merged(repo: Path, head: str, upstream: str):
    """(merge-tree result tree, ids of the rows its ledger holds)."""
    tree = _must(repo, "merge-tree", "--write-tree", head, upstream).splitlines()[0]
    return tree, [json.loads(x)["id"] for x in _must(repo, "show", tree + ":" + LEDGER).splitlines()]


def _main_deletes_r2(repo: Path, b1: str) -> str:
    """main merges the box's commit, then removes r2 in an ordinary commit."""
    _must(repo, "checkout", "-q", "main")
    _dated(repo, 21, "merge", "-q", "--no-ff", "-m", "main merges the box", b1)
    _write_jsonl(repo / LEDGER, [{"id": "r1", "ts": "2026-12-01T00:00:00Z"}])
    _dated(repo, 22, "commit", "-qam", "main removes r2")
    return _must(repo, "rev-parse", "HEAD")


def test_a_row_the_other_side_deleted_is_not_a_loss_with_two_bases(tmp_path):
    """One base holds r2, the other never had it, and main removed it in a commit of its own.
    git names the base that lacks it, so a count against that one base refuses the merge."""
    repo, b1, o1, head = _criss_cross(tmp_path, box_day=5, main_day=6)
    upstream = _main_deletes_r2(repo, b1)
    assert sorted(_must(repo, "merge-base", "--all", head, upstream).split()) == sorted([b1, o1])
    assert _must(repo, "merge-base", head, upstream) == o1
    tree, ids = _merged(repo, head, upstream)
    assert ids == ["r1"]
    assert _run_guard(repo, head, tree, o1)[0] == 3  # the one-base count: a false refusal
    rc, out, err = _run_guard(repo, head, tree, upstream=upstream)
    assert rc == 0, f"expected rc=0, got {rc}: {out}{err}"


@pytest.mark.parametrize("box_day, main_day", [(5, 6), (6, 5)], ids=["git-names-main", "git-names-carrier"])
def test_a_hold_landing_loss_is_refused_whichever_base_git_names(tmp_path, box_day, main_day):
    """The incident: main took the box's commit as a parent but kept its own ledger (a hold
    landing is a merge commit), then went on appending. The merge drops r2 with no conflict."""
    repo, b1, o1, head = _criss_cross(tmp_path, box_day, main_day)
    held_tree = _must(repo, "rev-parse", o1 + "^{tree}")
    held = _dated(repo, 21, "commit-tree", held_tree, "-p", o1, "-p", b1, "-m", "hold landing")
    _must(repo, "checkout", "-q", "-B", "main", held)
    _append_jsonl(repo / LEDGER, {"id": "r9", "ts": "2026-12-15T00:00:00Z"})
    _dated(repo, 22, "commit", "-qam", "main appends its own row")
    upstream = _must(repo, "rev-parse", "HEAD")
    assert sorted(_must(repo, "merge-base", "--all", head, upstream).split()) == sorted([b1, o1])
    assert _must(repo, "merge-base", head, upstream) == (o1 if main_day > box_day else b1)
    tree, ids = _merged(repo, head, upstream)
    assert ids == ["r1", "r9"]
    rc, out, err = _run_guard(repo, head, tree, upstream=upstream)
    assert rc == 3 and "1 row(s)" in out, f"expected 1 row refused, got {rc}: {out}{err}"


def test_history_excuses_only_rows_a_base_held(tmp_path):
    """r2 was in a base and main removed it; r3 was appended after both bases and no side ever
    removed it. A merged result lacking both has lost exactly r3."""
    repo, b1, o1, _ = _criss_cross(tmp_path, box_day=5, main_day=6)
    _append_jsonl(repo / LEDGER, {"id": "r3", "ts": "2026-12-20T00:00:00Z"})
    _dated(repo, 20, "commit", "-qam", "box appends r3")
    head = _must(repo, "rev-parse", "HEAD")
    upstream = _main_deletes_r2(repo, b1)
    rc, out, err = _run_guard(repo, head, _must(repo, "rev-parse", upstream + "^{tree}"),
                              upstream=upstream)
    assert rc == 3 and "1 row(s)" in out, f"expected 1 row refused, got {rc}: {out}{err}"


def test_histories_with_no_common_commit_are_not_counted(tmp_path):
    repo = _init_repo_with_ledger(tmp_path, "unrelated")
    head = _must(repo, "rev-parse", "HEAD")
    tree = _must(repo, "rev-parse", head + "^{tree}")
    other = _must(repo, "commit-tree", tree, "-m", "an unrelated root")
    rc, out, err = _run_guard(repo, head, tree, upstream=other)
    assert rc == 0, f"expected rc=0, got {rc}: {out}{err}"
