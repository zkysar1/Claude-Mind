"""tick_churn_merge.py -- what goes back over a fast-forwarded agents/* file ().

The cron tick on a box with no loop used to put the OLD local bytes back over the merged file.
A cache copy older than HEAD then stayed a modified file, and the next commit of the tree
published it as a commit that removes the peers' rows (g-115-12657). This helper merges the
copy with the incoming version through the file's own merge driver, and answers one of four
verdicts. Every refusal here is paired with the smallest change to the SAME input that yields a
merge (guard-4166), so a test cannot pass on an input that could never have merged.

The merge drivers are the real ones (git-merge-ayoai-ledger / git-merge-journal-md), registered
the way install-git-hooks.sh registers them, so a driver that changes under this helper turns a
test red instead of letting the helper drift from it.
"""
from __future__ import annotations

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

from _bash_helpers import BASH  # noqa: E402
import tick_churn_merge as t  # noqa: E402

LEDGER = "agents/alpha/experience.jsonl"
JOURNAL = "agents/alpha/journal/2026/10/2026-10-27.md"
REPORT = "agents/alpha/weakness-report.yaml"
INDEX = "agents/alpha/experiential-index.yaml"
PLAIN = "agents/alpha/plain.txt"

ATTRIBUTES = (
    "agents/*/experience.jsonl merge=ayoai-ledger\n"
    "agents/*/journal/**/*.md merge=ayoai-journal-md\n"
    "agents/*/weakness-report.yaml merge=ayoai-ledger\n"
    "agents/*/experiential-index.yaml merge=ayoai-ledger\n"
    "agents/*/union.txt merge=union\n"
    "agents/*/skill-invocations.jsonl merge=union\n"
    "agents/*/bin.dat -merge\n"
    "agents/*/refuse.jsonl merge=stub-refuse\n"
    "agents/*/empty.jsonl merge=stub-empty\n"
    "agents/*/slow.jsonl merge=stub-slow\n"
)
DRIVERS = {
    "ayoai-ledger": f"bash {CORE_SCRIPTS.as_posix()}/git-merge-ayoai-ledger.sh %O %A %B %P",
    "ayoai-journal-md": f"bash {CORE_SCRIPTS.as_posix()}/git-merge-journal-md.sh %O %A %B %P",
    "stub-refuse": "false %O %A %B %P",
    "stub-empty": "sh -c ': > \"$1\"' _ %A",
    "stub-slow": "sh -c 'sleep 5' _ %A",
}


class Repo:
    def __init__(self, root: Path):
        self.root = root

    def git(self, *args: str) -> str:
        r = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"git {' '.join(args)}: {r.stderr}"
        return r.stdout.strip()

    def commit(self, rel: str, data: bytes) -> str:
        """Commit one file's bytes and return the new HEAD."""
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        self.git("add", "--", rel)
        self.git("commit", "-q", "-m", f"c {rel}")
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    r = Repo(root)
    r.git("init", "-q", "-b", "main")
    r.git("config", "user.email", "t@test.local")
    r.git("config", "user.name", "t")
    for name, command in DRIVERS.items():
        r.git("config", f"merge.{name}.driver", command)
    (root / ".gitattributes").write_text(ATTRIBUTES, encoding="utf-8", newline="\n")
    r.git("add", ".gitattributes")
    r.git("commit", "-q", "-m", "attributes")
    return r


def rec(i, count=1):
    return {"id": f"e{i}", "created": f"2026-10-0{i}T00:00:00", "type": "x",
            "summary": f"summary of experience number {i}",
            "retrieval_stats": {"retrieval_count": count, "times_useful": 0, "times_noise": 0,
                                "times_inferred_useful": 0, "last_retrieved": None, "utility_ratio": 0.0}}


def jl(records) -> bytes:
    return "".join(json.dumps(r) + "\n" for r in records).encode()


def ids(data: bytes) -> list:
    return [json.loads(x)["id"] for x in data.decode().splitlines() if x.strip()]


def run_driver(script: str, tmp_path: Path, base: bytes, ours: bytes, theirs: bytes, path: str) -> bytes:
    """A merge driver exactly as git calls it: files for %O %A %B, the result left in %A."""
    for name, data in (("o", base), ("a", ours), ("b", theirs)):
        (tmp_path / name).write_bytes(data)
    subprocess.run([BASH, (CORE_SCRIPTS / script).as_posix(), (tmp_path / "o").as_posix(),
                    (tmp_path / "a").as_posix(), (tmp_path / "b").as_posix(), path],
                   capture_output=True, timeout=60, check=True)
    return (tmp_path / "a").read_bytes()


# --------------------------------------------------------------------------- #
# the base: a copy older than HEAD must not read as a copy that DELETED rows
# --------------------------------------------------------------------------- #
def test_a_copy_older_than_head_keeps_the_rows_head_holds_and_the_copy_lacks(repo, tmp_path):
    old_head = repo.commit(LEDGER, jl(rec(i) for i in range(1, 6)))
    theirs = repo.commit(LEDGER, jl(rec(i) for i in range(1, 7)))
    ours = jl([rec(1), rec(2), rec(3), rec(7)])   # lacks e4 e5 (HEAD's) and e6 (incoming), has e7
    verdict, detail, merged = t.decide(repo.root, LEDGER, old_head, theirs, ours)
    assert verdict == t.MERGED, detail
    assert sorted(ids(merged)) == [f"e{i}" for i in range(1, 8)], detail
    assert "effective base" in detail
    # CONTROL: the same driver with the old HEAD as the base reads e4 and e5 as rows the copy
    # DELETED and drops them. That is what the effective base is for; if this ever stops
    # holding, the driver has changed and the policy can be revisited.
    naive = run_driver("git-merge-ayoai-ledger.sh", tmp_path, jl(rec(i) for i in range(1, 6)), ours,
                       jl(rec(i) for i in range(1, 7)), LEDGER)
    assert "e4" not in ids(naive) and "e5" not in ids(naive), ids(naive)


def test_a_row_upstream_deleted_stays_deleted(repo):
    old_head = repo.commit(LEDGER, jl(rec(i) for i in range(1, 6)))
    theirs = repo.commit(LEDGER, jl(rec(i) for i in (1, 2, 3, 4, 6)))   # e5 deleted, e6 added
    ours = jl([rec(i) for i in range(1, 6)] + [rec(7)])                  # still holds e5
    verdict, detail, merged = t.decide(repo.root, LEDGER, old_head, theirs, ours)
    assert verdict == t.MERGED, detail
    assert sorted(ids(merged)) == ["e1", "e2", "e3", "e4", "e6", "e7"], detail


def test_effective_base_takes_out_only_rows_theirs_holds_and_ours_lacks():
    base = jl(rec(i) for i in range(1, 5))
    ours = jl([rec(1), rec(2)])
    theirs = jl([rec(1), rec(2), rec(3), rec(5)])    # e4 is gone upstream
    kept = t.effective_base(base, ours, theirs)
    assert ids(kept) == ["e1", "e2", "e4"]           # e3 held upstream and lacked by the copy: out
    # A row is named by its id, so an edit to the row does not make it a different row.
    edited = jl([rec(1), dict(rec(2), summary="edited upstream")])
    assert ids(t.effective_base(jl([rec(1), rec(2)]), jl([rec(1)]), edited)) == ["e1"]
    # Without an id the object names it, and without JSON the text does.
    assert t.effective_base(b"a\nb\nc\n", b"a\n", b"a\nb\n") == b"a\nc\n"
    assert t.effective_base(b'{"k":1}\n{"k":2}\n', b'{"k": 1}\n', b'{"k": 1}\n{"k":2}\n') == b'{"k":1}\n'


# --------------------------------------------------------------------------- #
# unchanged is decided on content, so the cache's bytes are not rewritten for a respelling
# --------------------------------------------------------------------------- #
def test_a_copy_that_already_holds_everything_is_unchanged_and_is_not_rewritten(repo):
    old_head = repo.commit(LEDGER, jl(rec(i) for i in range(1, 6)))
    theirs = repo.commit(LEDGER, jl(rec(i) for i in range(1, 7)))
    ours = jl([rec(i) for i in range(1, 7)] + [rec(7)])
    verdict, detail, merged = t.decide(repo.root, LEDGER, old_head, theirs, ours)
    assert (verdict, merged) == (t.UNCHANGED, None), detail
    # CONTROL: drop e6 from the copy and the same input merges.
    ours_stale = jl([rec(i) for i in range(1, 6)] + [rec(7)])
    assert t.decide(repo.root, LEDGER, old_head, theirs, ours_stale)[0] == t.MERGED


def test_unchanged_ignores_row_order_spelling_and_a_higher_counter(repo):
    old_head = repo.commit(LEDGER, jl(rec(i) for i in range(1, 4)))
    theirs = repo.commit(LEDGER, jl(rec(i) for i in range(1, 5)))
    reordered = jl([rec(4), rec(3), rec(2, count=9), rec(1)])    # e2 retrieved more often here
    respelled = reordered.replace(b'"id": "e4"', b'"id":"e4"')
    for ours in (reordered, respelled):
        verdict, detail, merged = t.decide(repo.root, LEDGER, old_head, theirs, ours)
        assert (verdict, merged) == (t.UNCHANGED, None), detail


def test_a_copy_equal_to_the_incoming_version_is_unchanged_before_any_merge(repo):
    old_head = repo.commit(PLAIN, b"a\n")
    theirs = repo.commit(PLAIN, b"a\nb\n")
    verdict, detail, merged = t.decide(repo.root, PLAIN, old_head, theirs, b"a\nb\n")
    assert (verdict, merged) == (t.UNCHANGED, None) and "equals the incoming version" in detail


def test_a_copy_with_nothing_of_its_own_takes_the_incoming_bytes_exactly(repo):
    old_head = repo.commit(LEDGER, jl(rec(i) for i in range(1, 6)))
    # Written in an order the driver would not produce, so only the incoming bytes match it.
    theirs_bytes = jl([rec(6), rec(1), rec(2), rec(3), rec(4), rec(5)])
    theirs = repo.commit(LEDGER, theirs_bytes)
    verdict, detail, merged = t.decide(repo.root, LEDGER, old_head, theirs, jl([rec(1), rec(2)]))
    assert verdict == t.MERGED and merged == theirs_bytes, detail
    assert "incoming bytes" in detail and "+4 -0" in detail


# --------------------------------------------------------------------------- #
# the other file kinds
# --------------------------------------------------------------------------- #
def test_a_journal_day_is_unioned_by_section_from_an_empty_base(repo, tmp_path):
    day1 = "# 2026-10-27\n\n## 01:00 — Goal: g-a\n\nbody a\n"
    day2 = day1 + "\n## 02:00 — Goal: g-b\n\nbody b\n"
    old_head = repo.commit(JOURNAL, day1.encode())
    theirs = repo.commit(JOURNAL, day2.encode())
    ours = "# 2026-10-27\n\n## 03:00 — Goal: g-c\n\nbody c\n".encode()    # older copy: lacks 01:00
    verdict, detail, merged = t.decide(repo.root, JOURNAL, old_head, theirs, ours)
    assert verdict == t.MERGED and "empty base" in detail, detail
    text = merged.decode()
    assert all(h in text for h in ("01:00 — Goal: g-a", "02:00 — Goal: g-b", "03:00 — Goal: g-c")), text
    assert "<<<<<<<" not in text
    # CONTROL: with the old HEAD as the base the driver reads 01:00 as a section the copy deleted.
    naive = run_driver("git-merge-journal-md.sh", tmp_path, day1.encode(), ours, day2.encode(), JOURNAL)
    assert b"01:00" not in naive, naive.decode()


def test_a_journal_section_both_sides_wrote_differently_is_a_conflict(repo):
    old_head = repo.commit(JOURNAL, b"# d\n\n## 09:00 - G\n\nbase\n")
    theirs = repo.commit(JOURNAL, b"# d\n\n## 09:00 - G\n\ntheirs\n")
    verdict, detail, merged = t.decide(repo.root, JOURNAL, old_head, theirs, b"# d\n\n## 09:00 - G\n\nours\n")
    assert (verdict, merged) == (t.CONFLICT, None), detail
    # CONTROL: the copy that did not touch that section merges.
    assert t.decide(repo.root, JOURNAL, old_head, theirs, b"# d\n\n## 08:00 - H\n\nmine\n")[0] == t.MERGED


def weakness_report(day, ids, notes) -> bytes:
    """A stamp from the script, then what the agent writes by hand."""
    entries = "".join(f"- id: {i}\n  detail: seen\n" for i in ids)
    return f"last_analyzed: '2026-12-0{day}T10:00:00'\nweaknesses:\n{entries}notes: {notes}\n".encode()


@pytest.mark.parametrize("ids,notes", [
    (["wk-1", "wk-9"], "same"),   # an entry only the copy holds
    (["wk-1"], "null"),           # a field it cleared
    (["wk-1"], "mine"),           # a wording of its own
])
def test_a_report_git_cannot_merge_is_kept_for_a_person(repo, tmp_path, ids, notes):
    """The caller deletes the copy after a merge and no commit holds it, so what the driver's merge by field lets
    go would be gone (g-378-19573). CONTROL: run as a real merge runs it, the driver merges the same three files."""
    base, theirs = weakness_report(1, ["wk-1"], "same"), weakness_report(2, ["wk-1", "wk-2"], "theirs")
    ours = weakness_report(1, ids, notes)
    old_head = repo.commit(REPORT, base)
    verdict, detail, merged = t.decide(repo.root, REPORT, old_head, repo.commit(REPORT, theirs), ours)
    assert (verdict, merged) == (t.CONFLICT, None), detail
    assert run_driver("git-merge-ayoai-ledger.sh", tmp_path, base, ours, theirs, REPORT)


def test_an_index_is_the_newest_copy(repo):
    """Its next recompute rewrites the whole file, so an older copy holds nothing to keep ()."""
    old, mine, incoming, newest = (f'last_updated: "2026-12-{day}"\nsummary:\n  total_resolved: {day}\n'.encode()
                                   for day in (19, 20, 21, 22))
    old_head, theirs = repo.commit(INDEX, old), repo.commit(INDEX, incoming)
    assert t.decide(repo.root, INDEX, old_head, theirs, mine)[::2] == (t.MERGED, incoming)
    assert t.decide(repo.root, INDEX, old_head, theirs, newest)[::2] == (t.UNCHANGED, None)


def test_a_copy_that_does_not_parse_still_takes_an_edit_made_elsewhere(repo):
    """Git merged this before the report had a route. A conflict would have the later ticks wait for a person."""
    old, new = (weakness_report(day, ["wk-1", "wk-2"], "same") for day in (1, 2))
    old_head, theirs = repo.commit(REPORT, old), repo.commit(REPORT, new)
    ours = old.replace(b"notes: same", b"notes: one: colon: too many")
    verdict, detail, merged = t.decide(repo.root, REPORT, old_head, theirs, ours)
    assert verdict == t.MERGED and merged == new.replace(b"notes: same", b"notes: one: colon: too many"), detail


def test_a_path_with_no_merge_attribute_takes_gits_text_merge(repo):
    old_head = repo.commit(PLAIN, b"1\n2\n3\n4\n5\n")
    theirs = repo.commit(PLAIN, b"one\n2\n3\n4\n5\n")
    verdict, detail, merged = t.decide(repo.root, PLAIN, old_head, theirs, b"1\n2\n3\n4\nfive\n")
    assert verdict == t.MERGED and merged == b"one\n2\n3\n4\nfive\n", detail
    assert "git text merge" in detail
    # CONTROL: both sides changing the same line is a conflict, not a guess.
    assert t.decide(repo.root, PLAIN, old_head, theirs, b"uno\n2\n3\n4\n5\n")[0] == t.CONFLICT


def test_merge_union_keeps_both_sides_lines(repo):
    path = "agents/alpha/union.txt"
    old_head = repo.commit(path, b"a\n")
    theirs = repo.commit(path, b"a\nfrom-theirs\n")
    verdict, detail, merged = t.decide(repo.root, path, old_head, theirs, b"a\nfrom-ours\n")
    assert verdict == t.MERGED and b"from-theirs" in merged and b"from-ours" in merged, detail


# --------------------------------------------------------------------------- #
# skip: no judgement possible, the copy goes back as it was
# --------------------------------------------------------------------------- #
def test_a_driver_the_clone_never_registered_is_skip(repo):
    old_head = repo.commit(LEDGER, jl([rec(1)]))
    theirs = repo.commit(LEDGER, jl([rec(1), rec(2)]))
    ours = jl([rec(1), rec(9)])
    repo.git("config", "--unset", "merge.ayoai-ledger.driver")
    verdict, detail, merged = t.decide(repo.root, LEDGER, old_head, theirs, ours)
    assert (verdict, merged) == (t.SKIP, None)
    assert "merge driver ayoai-ledger is not registered on this clone (guard-1290)" in detail
    # CONTROL: registered, the same input merges.
    repo.git("config", "merge.ayoai-ledger.driver", DRIVERS["ayoai-ledger"])
    assert t.decide(repo.root, LEDGER, old_head, theirs, ours)[0] == t.MERGED


def test_an_unset_merge_attribute_is_skip(repo):
    path = "agents/alpha/bin.dat"
    old_head = repo.commit(path, b"x\n")
    theirs = repo.commit(path, b"y\n")
    verdict, detail, _ = t.decide(repo.root, path, old_head, theirs, b"z\n")
    assert verdict == t.SKIP and "merge attribute is unset" in detail


def test_a_file_the_range_deleted_is_skip(repo):
    old_head = repo.commit(PLAIN, b"a\n")
    repo.git("rm", "-q", "--", PLAIN)
    repo.git("commit", "-q", "-m", "drop")
    gone = repo.git("rev-parse", "HEAD")
    verdict, detail, _ = t.decide(repo.root, PLAIN, old_head, gone, b"cache\n")
    assert verdict == t.SKIP and detail.startswith("not a regular file"), detail
    # CONTROL: the file as it was before the range is a regular file with readable bytes.
    assert t.blob_at(repo.root, old_head, PLAIN) == b"a\n" and t.blob_at(repo.root, gone, PLAIN) is None


@pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows")
def test_a_symlink_is_not_a_regular_file_and_is_skip(repo):
    old_head = repo.commit(PLAIN, b"a\n")
    repo.git("rm", "-q", "--", PLAIN)
    (repo.root / PLAIN).parent.mkdir(parents=True, exist_ok=True)
    (repo.root / PLAIN).symlink_to("elsewhere")
    repo.git("add", "--", PLAIN)
    repo.git("commit", "-q", "-m", "link")
    link = repo.git("rev-parse", "HEAD")
    assert t.decide(repo.root, PLAIN, old_head, link, b"cache\n")[0] == t.SKIP
    assert t.blob_at(repo.root, link, PLAIN) is None


def test_a_blank_old_head_is_skip_not_a_crash(repo):
    theirs = repo.commit(PLAIN, b"a\n")
    verdict, detail, _ = t.decide(repo.root, PLAIN, "", theirs, b"b\n")
    assert verdict == t.SKIP, detail


def test_a_driver_that_outlives_the_timeout_is_skip(repo):
    path = "agents/alpha/slow.jsonl"
    old_head = repo.commit(path, b"a\n")
    theirs = repo.commit(path, b"b\n")
    verdict, detail, _ = t.decide(repo.root, path, old_head, theirs, b"c\n", timeout=1)
    assert verdict == t.SKIP and "timed out after 1s" in detail, detail


# --------------------------------------------------------------------------- #
# conflict: the driver refused
# --------------------------------------------------------------------------- #
def test_a_driver_that_refuses_is_conflict(repo):
    path = "agents/alpha/refuse.jsonl"
    old_head = repo.commit(path, b"a\n")
    theirs = repo.commit(path, b"b\n")
    verdict, detail, merged = t.decide(repo.root, path, old_head, theirs, b"c\n")
    assert (verdict, merged) == (t.CONFLICT, None)
    assert detail.startswith("stub-refuse rc=1")
    # CONTROL: the same input with a copy equal to the incoming version never reaches the driver.
    assert t.decide(repo.root, path, old_head, theirs, b"b\n")[0] == t.UNCHANGED


def test_an_empty_result_for_two_non_empty_files_is_conflict_not_a_merge(repo):
    path = "agents/alpha/empty.jsonl"
    old_head = repo.commit(path, b"a\n")
    theirs = repo.commit(path, b"b\n")
    verdict, detail, merged = t.decide(repo.root, path, old_head, theirs, b"c\n")
    assert (verdict, merged) == (t.CONFLICT, None) and "empty result" in detail, detail


# --------------------------------------------------------------------------- #
# the pieces
# --------------------------------------------------------------------------- #
def test_expand_quotes_each_placeholder_for_the_shell_and_keeps_a_literal_percent():
    got = t.expand("drv %O %A %B %P 100%% %Z", "/t/base dir", "/t/o'urs", "/t/theirs", "agents/a b/x")
    assert got == "drv '/t/base dir' '/t/o'\"'\"'urs' /t/theirs 'agents/a b/x' 100% %Z"


def test_same_content_compares_rows_as_objects_and_counts_duplicates():
    assert t.same_content(b'{"a":1,"b":2}\n{"c":3}\n', b'{"c": 3}\n{"b":2,"a":1}\n')
    assert not t.same_content(b'{"a":1}\n', b'{"a":1}\n{"a":1}\n')
    assert t.same_content(b"x\n\ny\n", b"y\nx\n")        # blank lines are not content
    assert not t.same_content(b"x\n", b"X\n")


# --------------------------------------------------------------------------- #
# the command line: one line out, and the exit code is the verdict
# --------------------------------------------------------------------------- #
def _cli(repo, tmp_path, rel, base, theirs, ours: bytes):
    src, out = tmp_path / "ours", tmp_path / "out"
    src.write_bytes(ours)
    out.unlink(missing_ok=True)
    r = subprocess.run([sys.executable, str(CORE_SCRIPTS / "tick_churn_merge.py"), "--repo", str(repo.root),
                        "--path", rel, "--base-rev", base, "--theirs-rev", theirs,
                        "--ours", str(src), "--out", str(out)], capture_output=True, text=True, timeout=120)
    return r, out


def test_the_command_line_prints_one_verdict_line_and_exits_with_its_code(repo, tmp_path):
    old_head = repo.commit(LEDGER, jl(rec(i) for i in range(1, 4)))
    theirs = repo.commit(LEDGER, jl(rec(i) for i in range(1, 5)))
    r, out = _cli(repo, tmp_path, LEDGER, old_head, theirs, jl([rec(1), rec(9)]))
    assert r.returncode == 0 and r.stdout.count("\n") == 1 and r.stdout.startswith("merged\t"), r.stdout + r.stderr
    assert sorted(ids(out.read_bytes())) == ["e1", "e2", "e3", "e4", "e9"]
    r, out = _cli(repo, tmp_path, LEDGER, old_head, theirs, jl(rec(i) for i in range(1, 5)))
    assert r.returncode == 0 and r.stdout.startswith("unchanged\t") and not out.exists()
    path = "agents/alpha/refuse.jsonl"
    b0, t0 = repo.commit(path, b"a\n"), repo.commit(path, b"b\n")
    r, out = _cli(repo, tmp_path, path, b0, t0, b"c\n")
    assert r.returncode == 1 and r.stdout.startswith("conflict\t") and not out.exists()
    r, out = _cli(repo, tmp_path, "agents/alpha/missing.jsonl", b0, t0, b"c\n")
    assert r.returncode == 2 and r.stdout.startswith("skip\t") and not out.exists()


def test_the_command_line_turns_a_crash_into_skip(repo, tmp_path):
    old_head = repo.commit(PLAIN, b"a\n")
    theirs = repo.commit(PLAIN, b"b\n")
    r = subprocess.run([sys.executable, str(CORE_SCRIPTS / "tick_churn_merge.py"), "--repo", str(repo.root),
                        "--path", PLAIN, "--base-rev", old_head, "--theirs-rev", theirs,
                        "--ours", str(tmp_path / "no-such-file"), "--out", str(tmp_path / "out")],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 2 and r.stdout.startswith("skip\tFileNotFoundError"), r.stdout + r.stderr


# --------------------------------------------------------------------------- #
# line ends: a Windows checkout writes a text file CRLF while its blobs hold LF
# --------------------------------------------------------------------------- #
SKILLS = "agents/alpha/skill-invocations.jsonl"
SKILL_ROWS = [json.dumps({"ts": f"2026-12-0{i}T00:00:00", "skill": f"skill-{i}"}) + "\n" for i in range(1, 6)]


def test_a_crlf_copy_of_an_lf_stored_union_ledger_gets_each_row_once(repo):
    # Measured 2026-12-05 on an agent's skill-invocations.jsonl (merge=union): the CRLF copy matched no line of
    # the LF blobs, the whole file was one conflict, --union kept both sides, and every row came back twice.
    old_head = repo.commit(SKILLS, "".join(SKILL_ROWS[:3]).encode())
    theirs = repo.commit(SKILLS, "".join(SKILL_ROWS[:4]).encode())                     # upstream adds row 4
    ours = "".join(SKILL_ROWS[:3]).replace("\n", "\r\n").encode() + SKILL_ROWS[4].encode()  # CRLF checkout + a local row
    verdict, detail, merged = t.decide(repo.root, SKILLS, old_head, theirs, ours)
    assert verdict == t.MERGED, detail
    assert sorted(merged.decode().splitlines(keepends=True)) == sorted(SKILL_ROWS), merged
    assert b"\r" not in merged, merged
    assert "+1 -0" in detail, detail
    # CONTROL: the same copy with LF line ends merges to the same bytes.
    lf = t.decide(repo.root, SKILLS, old_head, theirs, ours.replace(b"\r\n", b"\n"))
    assert (lf[0], lf[2]) == (verdict, merged), lf[1]


def test_a_crlf_copy_as_new_as_the_incoming_version_is_unchanged(repo):
    old_head = repo.commit(SKILLS, "".join(SKILL_ROWS[:3]).encode())
    theirs = repo.commit(SKILLS, "".join(SKILL_ROWS[:4]).encode())
    ours = "".join(SKILL_ROWS[:4]).replace("\n", "\r\n").encode()
    verdict, detail, merged = t.decide(repo.root, SKILLS, old_head, theirs, ours)
    assert (verdict, merged) == (t.UNCHANGED, None), detail


def test_a_blob_that_holds_crlf_merges_as_it_is(repo):
    # Only line ends git would convert are converted: when the stored file holds CRLF, the copy's CRLF is its
    # content, and the copy merges against the blobs byte for byte.
    repo.git("config", "core.autocrlf", "false")   # store the CRLF bytes as given, on any box
    crlf = [r.replace("\n", "\r\n") for r in SKILL_ROWS]
    old_head = repo.commit(SKILLS, "".join(crlf[:3]).encode())
    theirs = repo.commit(SKILLS, "".join(crlf[:4]).encode())
    verdict, detail, merged = t.decide(repo.root, SKILLS, old_head, theirs, "".join(crlf[:3] + crlf[4:]).encode())
    assert verdict == t.MERGED, detail
    assert sorted(merged.decode().splitlines(keepends=True)) == sorted(crlf), merged
