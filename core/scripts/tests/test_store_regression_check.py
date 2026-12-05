"""test_store_regression_check.py -- the stale-copy detector (, outcome 5).

Hermetic: every case builds a throwaway git repo with scripted commits, so nothing
here reads the real history. The cases mirror what a 30-day replay of the real
history found: stale overwrites that lose ids, bring archived ids back, roll
counters backward and shorten past journal days, and the archive sweep that looks
the same in a row count and is not a loss.

Each rule has a POSITIVE control (it fires on the known-bad shape) and a NEGATIVE
control (it stays quiet on the look-alike), because a detector whose silence is
read as a clean result has to be shown able to fire (guard-5501, guard-2421).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import store_regression_check as src  # noqa: E402

AGENT = "alpha"
IDX = f"{src.AGENTS_PARENT_DIR}/{AGENT}/experience.jsonl"
ARC = f"{src.AGENTS_PARENT_DIR}/{AGENT}/experience-archive.jsonl"
DAY = "2026-10-15T10:00:00+0000"


def journal(day: str) -> str:
    return f"{src.AGENTS_PARENT_DIR}/{AGENT}/journal/{day[:4]}/{day[5:7]}/{day}.md"


def row(rid: str, count: int = 0, noise: int = 0, **extra) -> str:
    return json.dumps({"id": rid, "title": f"t-{rid}", **extra, "retrieval_stats": {
        "retrieval_count": count, "times_useful": 0, "times_noise": noise, "times_inferred_useful": 0}})


def jsonl(*rows: str) -> str:
    return "\n".join(rows) + "\n"


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    p = subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args], capture_output=True,
                       text=True, env={**os.environ, **(env or {})})
    assert p.returncode == 0, f"git {' '.join(args)}: {p.stderr}"
    return p.stdout.strip()


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@test.local")
    return r


def commit(repo: Path, files: dict, msg: str = "c", date: str = DAY) -> str:
    """Write (or delete, when the value is None) the given files and commit them."""
    for rel, content in files.items():
        p = repo / rel
        assert str(p.resolve()).startswith(str(repo.resolve())), p  # guard-7706: never write outside tmp
        if content is None:
            git(repo, "rm", "-q", rel)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
        git(repo, "add", rel)
    git(repo, "commit", "-q", "-m", msg, env={"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date})
    return git(repo, "rev-parse", "HEAD")


def run(repo: Path, base: str, tip: str = "HEAD", **kw) -> "src.Result":
    return src.scan(repo, base, git(repo, "rev-parse", tip), **kw)


def fired(res, rule: str = "index"):
    return [f for f in res.findings if f["rule"] == rule]


# --------------------------------------------------------------------------- #
# the index rules
# --------------------------------------------------------------------------- #
def test_stale_overwrite_that_drops_ids_fires_lost(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"))})
    commit(repo, {IDX: jsonl(row("a"))}, "chore: pre-launch store appends")
    res = run(repo, base)
    (f,) = fired(res)
    assert f["lost"] == 2 and f["moved_to_archive"] == 0
    assert sorted(f["lost_sample"]) == ["b", "c"]
    assert f["subject"] == "chore: pre-launch store appends"


def test_archive_sweep_with_the_same_row_drop_is_not_a_loss(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"))})
    commit(repo, {IDX: jsonl(row("a")), ARC: jsonl(row("b"), row("c"))}, "sweep")
    res = run(repo, base)
    assert res.findings == [] and res.scanned == 1 and res.index_sections == 1


def test_ids_that_leave_the_archive_for_the_live_index_fire_resurrected(repo):
    base = commit(repo, {IDX: jsonl(row("a")), ARC: jsonl(row("z"))})
    commit(repo, {IDX: jsonl(row("a"), row("z"))}, "stale sweep copy")
    (f,) = fired(run(repo, base))
    assert f["resurrected"] == 1 and f["lost"] == 0 and f["resurrected_sample"] == ["z"]


def test_counters_going_backward_fire_without_any_lost_id(repo):
    base = commit(repo, {IDX: jsonl(row("a", count=5), row("b", count=2))})
    commit(repo, {IDX: jsonl(row("a", count=4), row("b", count=2))})
    (f,) = fired(run(repo, base))
    assert f["counters_backward"] == 1 and f["lost"] == 0 and f["backward_sample"] == ["a"]


def test_appends_forward_counters_and_unrelated_edits_are_quiet(repo):
    base = commit(repo, {IDX: jsonl(row("a", count=5), row("b", count=2))})
    commit(repo, {IDX: jsonl(row("a", count=6), row("b", count=2, title="edited"), row("c"))})
    assert run(repo, base).findings == []


def test_old_rows_that_left_without_their_archive_half_are_a_split_sweep_not_a_loss(repo):
    """A sweep's live half and archive half can land in different commits on different lines of
    history; 4 of 11 index fires in 30 days of history were that. Only rows old enough to have
    been swept qualify, and the summary still says how many it set aside."""
    old = "2026-08-20T00:00:00"
    base = commit(repo, {IDX: jsonl(row("a"), row("o1", created=old), row("o2", created=old))})
    commit(repo, {IDX: jsonl(row("a"))}, "live half of a sweep")
    res = run(repo, base)
    assert res.findings == [] and res.sweep_eligible == 2
    assert "2 row(s) the archive sweep could have moved (30+ days old, or flagged archived)" in src.format_text(res)


def test_a_young_row_that_left_is_lost_even_beside_old_ones(repo):
    old, young = "2026-08-20T00:00:00", "2026-10-14T09:00:00"
    base = commit(repo, {IDX: jsonl(row("a"), row("o1", created=old), row("y1", created=young))})
    commit(repo, {IDX: jsonl(row("a"))}, "stale copy")
    (f,) = fired(run(repo, base))
    assert f["lost"] == 1 and f["sweep_eligible"] == 1 and f["lost_sample"] == ["y1"]


def test_the_sweep_floor_is_inclusive_at_exactly_thirty_days(repo):
    # the commit is dated 2026-10-15 and the sweep archives age_days >= 30: 09-15 is old, 09-16 is not
    base = commit(repo, {IDX: jsonl(row("a"), row("edge", created="2026-09-15T23:59:59"),
                                    row("under", created="2026-09-16T00:00:00"))})
    commit(repo, {IDX: jsonl(row("a"))}, "stale copy")
    (f,) = fired(run(repo, base))
    assert f["lost_sample"] == ["under"] and f["sweep_eligible"] == 1


def test_a_row_with_no_readable_created_date_counts_as_lost(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("undated"), row("garbled", created="not-a-date"),
                                    row("numeric", created=20260101))})
    commit(repo, {IDX: jsonl(row("a"))}, "stale copy")
    (f,) = fired(run(repo, base))
    assert f["lost"] == 3 and f["sweep_eligible"] == 0


def test_the_age_exemption_covers_the_lost_rule_only(repo):
    old = "2026-08-20T00:00:00"
    base = commit(repo, {IDX: jsonl(row("a", count=5), row("o1", created=old))})
    commit(repo, {IDX: jsonl(row("a", count=4))}, "stale copy")
    (f,) = fired(run(repo, base))
    assert f["lost"] == 0 and f["sweep_eligible"] == 1 and f["counters_backward"] == 1


def test_a_young_row_already_flagged_archived_is_one_the_sweep_moves_at_any_age(repo):
    # experience.py / the daemon's archive_sweep move every live row carrying archived=true
    young = "2026-10-14T09:00:00"
    base = commit(repo, {IDX: jsonl(row("a"), row("flagged", created=young, archived=True),
                                    row("plain", created=young, archived=False))})
    commit(repo, {IDX: jsonl(row("a"))}, "live half of a sweep")
    (f,) = fired(run(repo, base))
    assert f["lost_sample"] == ["plain"] and f["lost"] == 1 and f["sweep_eligible"] == 1


# The sweep exists twice: the CLI in core/scripts/experience.py and the daemon endpoint, which is
# the copy that runs (daemon-only wrappers). Either one moving makes SWEEP_FLOOR_DAYS wrong.
@pytest.mark.parametrize("rel", ["core/scripts/experience.py", "mind_api/src/endpoints/experience_write.py"])
def test_the_sweep_floor_is_the_one_the_sweep_uses(rel):
    text = (CORE_SCRIPTS.parent.parent / rel).read_text(encoding="utf-8")
    m = re.search(r"^ARCHIVE_UNUSED_AFTER_DAYS\s*=\s*(\d+)\s*$", text, re.M)
    assert m, f"{rel} no longer defines ARCHIVE_UNUSED_AFTER_DAYS: re-point SWEEP_FLOOR_DAYS"
    assert src.SWEEP_FLOOR_DAYS == int(m.group(1))


def test_a_deleted_index_loses_every_id_it_held(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    commit(repo, {IDX: None})
    (f,) = fired(run(repo, base))
    assert f["lost"] == 2


def test_a_new_index_file_and_the_root_commit_have_nothing_to_lose(repo):
    root = commit(repo, {IDX: jsonl(row("a"))})
    other = f"{src.AGENTS_PARENT_DIR}/bravo/experience.jsonl"
    commit(repo, {other: jsonl(row("x"))})
    res = run(repo, root)
    assert res.findings == [] and res.index_sections == 1
    assert src.candidate_commits(repo, git(repo, "rev-list", "--max-parents=0", "HEAD"), "HEAD")  # the root is excluded by base..tip


def test_a_changed_row_that_is_not_json_does_not_crash_the_counter_check(repo):
    base = commit(repo, {IDX: jsonl(row("a", count=3))})
    commit(repo, {IDX: '{"id": "a", "retrieval_stats": {oops\n'})
    res = run(repo, base)
    assert fired(res) == []


def test_an_index_that_parses_to_zero_ids_warns_instead_of_reading_as_empty(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    commit(repo, {IDX: "not a row\nnor this\n"})
    res = run(repo, base)
    (f,) = fired(res)
    assert f["lost"] == 2                      # the ids are gone from the live index
    assert any("parsed to 0 ids" in w for w in res.warnings), res.warnings
    assert res.rows_without_id == 2


# --------------------------------------------------------------------------- #
# the journal rule
# --------------------------------------------------------------------------- #
def test_a_past_journal_day_that_shrinks_fires(repo):
    day = "2026-10-03"
    base = commit(repo, {journal(day): "## 01:00\nx\n## 02:00\ny\n## 03:00\nz\n"})
    commit(repo, {journal(day): "## 01:00\nx\n"})
    (f,) = fired(run(repo, base), "journal")
    assert f["lines_removed"] == 4 and f["lines_added"] == 0 and f["day"] == day


def test_journal_growth_and_a_same_day_rewrite_are_quiet(repo):
    past, today = "2026-10-03", "2026-10-15"
    base = commit(repo, {journal(past): "## 01:00\nx\n", journal(today): "## 01:00\nx\n## 02:00\ny\n"})
    commit(repo, {journal(past): "## 01:00\nx\n## 02:00\ny\n", journal(today): "## 01:00\nx\n"})
    assert run(repo, base).findings == []


def test_journal_fires_only_when_more_lines_left_than_arrived(repo):
    day = "2026-10-03"
    base = commit(repo, {journal(day): "a\nb\n"})
    commit(repo, {journal(day): "a\nc\n"})  # one out, one in: an edit, not a shrink
    assert run(repo, base).findings == []


# --------------------------------------------------------------------------- #
# retirement: a store that left git on purpose is counted, not fired ()
# --------------------------------------------------------------------------- #
IGN = f"{src.AGENTS_PARENT_DIR}/.gitignore"
# the shape the move of the agent stores prescribes: anchored rules in a nested ignore file
STEP4_RULES = "/*/experience.jsonl\n/*/experience-archive.jsonl\n/*/journal/\n"
JDAY = "2026-10-03"
UNTRACK = "chore: untrack the loop-written stores"


def seed_stores(repo: Path) -> str:
    return commit(repo, {IDX: jsonl(row("a"), row("b"), row("c")), ARC: jsonl(row("z")),
                         journal(JDAY): "## 01:00\nx\n## 02:00\ny\n"})


def untrack_stores(repo: Path, rules: str | None = STEP4_RULES) -> str:
    files = {IDX: None, ARC: None, journal(JDAY): None}
    if rules is not None:
        files[IGN] = rules
    return commit(repo, files, UNTRACK)


def test_untracking_the_stores_under_a_committed_ignore_rule_retires_them_without_firing(repo, capsys):
    base = seed_stores(repo)
    untrack_stores(repo)
    res = run(repo, base)
    assert res.findings == [] and res.scanned == 1
    assert res.retired == 2 and res.index_sections == 0 and res.journal_sections == 0
    assert res.retired_by == {f"{IGN}:1:/*/experience.jsonl": 1, f"{IGN}:3:/*/journal/": 1}
    text = src.format_text(res)
    assert "2 watched path(s) were removed from git" in text and "FIRE" not in text
    assert src.main(["--repo", str(repo), "--base", base]) == 0
    assert "retired from git, not a regression" in capsys.readouterr().out


def test_the_same_untracking_without_an_ignore_rule_still_fires(repo):
    """CONTROL for the case above: the ignore file is the only difference."""
    base = seed_stores(repo)
    untrack_stores(repo, rules=None)
    res = run(repo, base)
    assert res.retired == 0 and res.retired_by == {}
    (fi,) = fired(res)
    (fj,) = fired(res, "journal")
    assert fi["lost"] == 3 and fj["lines_removed"] == 4


def test_a_stale_copy_committed_before_the_store_was_untracked_still_fires(repo):
    """Only the commit that REMOVES a path from git is exempt: a stale copy committed while the store
    was still in git lost rows, whatever became of the store afterwards."""
    base = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"))})
    stale = commit(repo, {IDX: jsonl(row("a"))}, "stale copy")
    commit(repo, {IDX: None, IGN: STEP4_RULES}, UNTRACK)
    res = run(repo, base)
    (f,) = fired(res)
    assert f["commit"] == stale and f["lost"] == 2
    assert res.retired == 1                   # the untracking commit is retired, the stale copy before it is not


def test_a_store_that_is_back_in_the_tip_tree_is_judged_as_before(repo):
    base = seed_stores(repo)
    untracked = untrack_stores(repo)
    (repo / IDX).parent.mkdir(parents=True, exist_ok=True)
    (repo / IDX).write_text(jsonl(row("a")), encoding="utf-8")
    git(repo, "add", "-f", IDX)               # forced back in although the rule ignores it
    git(repo, "commit", "-q", "-m", "force the index back", env={"GIT_COMMITTER_DATE": DAY, "GIT_AUTHOR_DATE": DAY})
    res = run(repo, base)
    (f,) = fired(res)
    assert f["commit"] == untracked and f["lost"] == 3
    assert fired(res, "journal") == [] and res.retired == 1       # the journal day never came back


@pytest.mark.parametrize("where", ["info-exclude", "uncommitted-gitignore"])
def test_a_rule_only_this_box_holds_does_not_retire(repo, where):
    """.git/info/exclude and an uncommitted .gitignore differ per box; a verdict that read them would
    depend on which box scanned (rb-2749), and a box could silence the alarm for itself. The tip DOES
    commit an ignore file (one that names no store), so the rules probe runs and answers not ignored."""
    base = seed_stores(repo)
    if where == "info-exclude":
        (repo / ".git" / "info").mkdir(exist_ok=True)
        (repo / ".git" / "info" / "exclude").write_text(f"{src.AGENTS_PARENT_DIR}/*/experience.jsonl\n", encoding="utf-8")
    else:
        local = repo / src.AGENTS_PARENT_DIR / AGENT / ".gitignore"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text("experience.jsonl\njournal/\n", encoding="utf-8")
    live = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", "--no-index", IDX])
    assert live.returncode == 0, "premise: git on this box ignores the store, by a rule no commit holds"
    untrack_stores(repo, rules="*.tmp\n")
    res = run(repo, base)
    assert res.retired == 0 and len(fired(res)) == 1 and len(fired(res, "journal")) == 1


def test_a_negated_rule_and_an_uncovered_path_keep_firing_beside_a_retired_one(repo):
    bravo = f"{src.AGENTS_PARENT_DIR}/bravo/experience.jsonl"
    base = commit(repo, {IDX: jsonl(row("a"), row("b")), bravo: jsonl(row("x")), journal(JDAY): "## 01:00\nx\n"})
    commit(repo, {IDX: None, bravo: None, journal(JDAY): None,
                  IGN: "/*/experience.jsonl\n!/alpha/experience.jsonl\n"}, UNTRACK)
    res = run(repo, base)
    assert res.retired == 1 and res.retired_by == {f"{IGN}:1:/*/experience.jsonl": 1}
    assert [f["path"] for f in fired(res)] == [IDX]                          # a negated rule re-includes it
    assert [f["path"] for f in fired(res, "journal")] == [journal(JDAY)]     # no rule names journals


def test_ignore_files_at_the_root_and_below_the_agents_dir_count_too(repo):
    ap = src.AGENTS_PARENT_DIR
    bravo = f"{ap}/bravo/experience.jsonl"
    base = commit(repo, {IDX: jsonl(row("a")), bravo: jsonl(row("x")), journal(JDAY): "## 01:00\nx\n"})
    commit(repo, {IDX: None, bravo: None, journal(JDAY): None,
                  ".gitignore": f"{ap}/bravo/experience.jsonl\n",
                  f"{ap}/{AGENT}/.gitignore": "experience.jsonl\njournal/\n"}, UNTRACK)
    res = run(repo, base)
    assert res.findings == [] and res.retired == 3
    assert sorted(res.retired_by) == sorted([f".gitignore:1:{ap}/bravo/experience.jsonl",
                                             f"{ap}/{AGENT}/.gitignore:1:experience.jsonl",
                                             f"{ap}/{AGENT}/.gitignore:2:journal/"])


def test_the_retired_line_names_the_busiest_rules_and_counts_the_rest(repo):
    names = ["a1", "a2", "a3", "a4"]
    stores = {f"{src.AGENTS_PARENT_DIR}/{n}/experience.jsonl": jsonl(row(n)) for n in names}
    base = commit(repo, stores)
    commit(repo, {**{p: None for p in stores}, IGN: "".join(f"/{n}/experience.jsonl\n" for n in names)}, UNTRACK)
    res = run(repo, base)
    assert res.retired == 4 and len(res.retired_by) == 4 and res.findings == []
    assert "+1 more rule(s)" in src.format_text(res)


def test_a_probe_that_cannot_run_retires_nothing_and_says_so(repo, monkeypatch):
    base = seed_stores(repo)
    untrack_stores(repo)

    def boom(root, paths):
        raise src.GitError("check-ignore blew up")

    monkeypatch.setattr(src, "_check_ignore", boom)
    res = run(repo, base)
    assert res.retired == 0 and len(fired(res)) == 1 and len(fired(res, "journal")) == 1
    assert any("retirement check could not run" in w for w in res.warnings), res.warnings
    assert "WARN retirement check could not run" in src.format_text(res)


def test_untracking_many_days_costs_a_fixed_number_of_git_calls(repo, monkeypatch):
    """The commit that untracks every journal day names thousands of paths; a process per path would
    spend the 25 s budget and leave the commit NOT EXAMINED. 120 paths stand in for them."""
    days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(120)]
    base = commit(repo, {journal(d): f"## 01:00\n{d}\n" for d in days})
    commit(repo, {**{journal(d): None for d in days}, IGN: "/*/journal/\n"}, UNTRACK)
    calls = []
    real = subprocess.run

    def spy(cmd, *a, **kw):
        calls.append(cmd)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    res = run(repo, base)
    assert res.retired == len(days) and res.findings == []
    assert len(calls) < 20, f"{len(calls)} git calls for {len(days)} paths"


def test_a_git_dir_in_the_environment_does_not_redirect_the_rules_probe(repo, monkeypatch):
    """Run from a hook, git carries GIT_DIR. The throwaway repo must not read the scanned repo's rules:
    here the tip commits an ignore file that names no store, and only this box's info/exclude does."""
    base = seed_stores(repo)
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "exclude").write_text(f"{src.AGENTS_PARENT_DIR}/*/experience.jsonl\n", encoding="utf-8")
    untrack_stores(repo, rules="*.tmp\n")
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    res = run(repo, base)
    assert res.retired == 0 and len(fired(res)) == 1


def test_absent_at_refuses_a_revision_that_does_not_resolve(repo):
    commit(repo, {IDX: jsonl(row("a"))})
    assert src._absent_at(repo, "HEAD", [IDX, "no/such/path"]) == {"no/such/path"}   # CONTROL: present AND absent
    with pytest.raises(src.GitError):
        src._absent_at(repo, "0" * 40, [IDX])      # every path would read absent: a probe that read it is no probe


# --------------------------------------------------------------------------- #
# range handling
# --------------------------------------------------------------------------- #
def test_a_stale_commit_on_a_side_branch_is_found_and_the_merge_is_not_counted_twice(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"))})
    git(repo, "checkout", "-q", "-b", "side")
    stale = commit(repo, {IDX: jsonl(row("a"))}, "stale")
    git(repo, "checkout", "-q", "main")
    commit(repo, {"other.txt": "x\n"}, "unrelated")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge side", "side", env={"GIT_COMMITTER_DATE": DAY})
    res = run(repo, base)
    assert [f["commit"] for f in res.findings] == [stale]
    assert res.candidates == 1


def test_a_merge_whose_resolution_drops_an_id_is_the_documented_blind_spot(repo):
    """Pins the LIMIT in the module docstring: a merge result is not examined. The merge here
    differs from BOTH parents on the index, so git lists it unless --no-merges keeps it out."""
    base = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, {IDX: jsonl(row("a"), row("b"), row("d"))}, "side append")
    git(repo, "checkout", "-q", "main")
    commit(repo, {IDX: jsonl(row("a"), row("b"), row("e"))}, "main append")
    p = subprocess.run(["git", "-C", str(repo), "merge", "--no-commit", "--no-ff", "side"], capture_output=True, text=True)
    assert p.returncode != 0, "premise: both sides appended at the same place, so the merge must conflict"
    (repo / IDX).write_text(jsonl(row("b"), row("d"), row("e")), encoding="utf-8")   # a resolution that dropped "a"
    git(repo, "add", IDX)
    git(repo, "commit", "-q", "-m", "bad merge resolution", env={"GIT_COMMITTER_DATE": DAY, "GIT_AUTHOR_DATE": DAY})
    res = run(repo, base)
    assert res.candidates == 2 and res.scanned == 2      # the two honest appends, not the merge
    assert res.findings == []


def test_a_stale_commit_that_a_later_merge_resolved_away_is_still_found(repo):
    """git's default history simplification follows only the parent a merge is identical to, so a
    plain `git log -- <path>` would not list the stale commit here (the premise is asserted)."""
    base = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"))})
    git(repo, "checkout", "-q", "-b", "side")
    honest = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"), row("d"))}, "honest append")
    git(repo, "checkout", "-q", "main")
    stale = commit(repo, {IDX: jsonl(row("a"))}, "stale overwrite")
    git(repo, "merge", "-q", "--no-ff", "-X", "theirs", "-m", "resolved to the side", "side",
        env={"GIT_COMMITTER_DATE": DAY, "GIT_AUTHOR_DATE": DAY})
    default_view = git(repo, "log", "--no-merges", "--format=%H", f"{base}..HEAD", "--", IDX).split()
    assert default_view == [honest], default_view
    res = run(repo, base)
    assert [f["commit"] for f in res.findings] == [stale]


def test_the_cap_stops_the_scan_and_says_how_much_was_not_examined(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"), row("d"))})
    commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"))}, "stale one")
    commit(repo, {IDX: jsonl(row("a"), row("b"))}, "stale two")
    res = run(repo, base, max_commits=1)
    assert res.candidates == 2 and res.scanned == 1 and res.not_examined == 1
    assert "NOT EXAMINED: 1" in src.format_text(res)
    assert [f["subject"] for f in res.findings] == ["stale two"]  # newest first


def test_a_zero_time_budget_scans_nothing_and_says_so(repo):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    commit(repo, {IDX: jsonl(row("a"))})
    res = run(repo, base, time_budget=-1.0)
    assert res.scanned == 0 and res.not_examined == 1 and res.findings == []
    assert "NOT EXAMINED: 1" in src.format_text(res)


# --------------------------------------------------------------------------- #
# the CLI contract: exit codes, the watermark, output
# --------------------------------------------------------------------------- #
def test_cli_exit_codes_and_clean_output_is_empty(repo, capsys):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    assert src.main(["--repo", str(repo), "--base", base]) == 0
    assert capsys.readouterr().out == ""
    commit(repo, {IDX: jsonl(row("a"))}, "stale")
    assert src.main(["--repo", str(repo), "--base", base]) == 1
    out = capsys.readouterr().out
    assert out.count("FIRE ") == 1 and "lost=1" in out and f"parent={base[:12]}" in out


def test_cli_cannot_run_exits_2_without_moving_the_watermark(repo, tmp_path, capsys):
    commit(repo, {IDX: jsonl(row("a"))})
    wm = tmp_path / "wm"
    assert src.main(["--repo", str(repo), "--base", "deadbeef" * 5, "--watermark", str(wm)]) == 2
    assert src.main(["--repo", str(repo), "--tip", "no-such-ref", "--watermark", str(wm)]) == 2
    assert src.main(["--repo", str(tmp_path / "not-a-repo")]) == 2
    assert not wm.exists()
    assert "cannot resolve" in capsys.readouterr().err


def test_watermark_first_run_scans_init_base_then_advances_and_never_rescans(repo, tmp_path, capsys):
    wm = tmp_path / "wm"
    base = commit(repo, {IDX: jsonl(row("a"), row("b"), row("c"))})
    stale = commit(repo, {IDX: jsonl(row("a"))}, "stale")
    args = ["--repo", str(repo), "--watermark", str(wm)]
    assert src.main([*args, "--init-base", base]) == 1                    # no file yet: scans init-base..tip
    assert wm.read_text().strip() == stale                                 # advanced to the tip
    capsys.readouterr()
    assert src.main(args) == 0                                             # same tip: nothing new, nothing printed
    assert capsys.readouterr().out == ""
    commit(repo, {IDX: jsonl(row("a"), row("z"))}, "honest append")
    assert src.main(args) == 0                                             # a clean commit after the finding
    commit(repo, {IDX: jsonl(row("a"))}, "stale again")
    assert src.main(args) == 1                                             # a second event fires once more
    assert src.main(args) == 0                                             # and only once


def test_no_advance_leaves_the_watermark_alone(repo, tmp_path):
    wm = tmp_path / "wm"
    base = commit(repo, {IDX: jsonl(row("a"))})
    wm.write_text(base + "\n")
    commit(repo, {IDX: jsonl(row("a"), row("b"))})
    assert src.main(["--repo", str(repo), "--watermark", str(wm), "--no-advance"]) == 0
    assert wm.read_text().strip() == base


def test_an_unknown_watermark_falls_back_to_init_base(repo, tmp_path):
    wm = tmp_path / "wm"
    wm.write_text("0123456789abcdef0123456789abcdef01234567\n")          # a sha this repo has never held
    base = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    commit(repo, {IDX: jsonl(row("a"))}, "stale")
    assert src.main(["--repo", str(repo), "--watermark", str(wm), "--init-base", base]) == 1


def test_a_watermark_the_repo_no_longer_knows_is_reported_not_silently_rebased(repo, tmp_path, capsys):
    """A rewritten history or a pruned object makes the stored base unresolvable. Re-basing at the
    tip with no output reads as a clean scan of a range nobody examined, so the scan says so once;
    a watermark that was simply never written is a first run, not a lost base, and stays quiet."""
    tip = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    gone = tmp_path / "gone"
    gone.write_text("0123456789abcdef0123456789abcdef01234567\n")
    assert src.main(["--repo", str(repo), "--watermark", str(gone)]) == 0
    out = capsys.readouterr().out
    assert "WARN base 0123456789ab does not resolve" in out and "NOT examined" in out, out
    assert gone.read_text().strip() == tip                                 # re-based, so it warns once
    assert src.main(["--repo", str(repo), "--watermark", str(gone)]) == 0
    assert capsys.readouterr().out == ""
    fresh = tmp_path / "fresh"                                             # CONTROL: never written
    assert src.main(["--repo", str(repo), "--watermark", str(fresh)]) == 0
    assert capsys.readouterr().out == "" and fresh.read_text().strip() == tip


def test_json_output_carries_the_shape_and_the_findings(repo, capsys):
    base = commit(repo, {IDX: jsonl(row("a"), row("b"))})
    commit(repo, {IDX: jsonl(row("a"))}, "stale")
    assert src.main(["--repo", str(repo), "--base", base, "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert {"base", "tip", "candidates", "scanned", "not_examined", "index_sections", "rows_parsed",
            "rows_without_id", "findings", "warnings", "retired", "retired_by"} <= set(doc)
    assert doc["findings"][0]["lost"] == 1 and doc["rows_parsed"] > 0


# --------------------------------------------------------------------------- #
# the watched paths follow the agents parent constant, not a literal
# --------------------------------------------------------------------------- #
def test_watched_paths_are_built_from_the_agents_parent_constant():
    ap = src.AGENTS_PARENT_DIR.strip("/")
    assert src.INDEX_PATH_RE.match(f"{ap}/zeta/experience.jsonl")
    assert not src.INDEX_PATH_RE.match(f"elsewhere/zeta/experience.jsonl")
    assert not src.INDEX_PATH_RE.match(f"{ap}/zeta/experience-archive.jsonl")   # the archive is read, never judged
    assert src.JOURNAL_PATH_RE.match(f"{ap}/zeta/journal/2026/10/2026-10-03.md")
    assert not src.JOURNAL_PATH_RE.match(f"{ap}/zeta/journal/2026/10/notes.md")


# --------------------------------------------------------------------------- #
# the rules on plain data
# --------------------------------------------------------------------------- #
def test_score_index_separates_moved_from_lost():
    p = src.parse_rows((jsonl(row("a"), row("b"), row("c"))).encode())
    c = src.parse_rows((jsonl(row("a"))).encode())
    s = src.score_index(p, c, set(), {b"b"})
    assert s.lost == [b"c"] and s.moved_to_archive == 1 and s.fires
    assert not src.score_index(p, c, set(), {b"b", b"c"}).fires


def test_score_index_without_a_commit_date_makes_no_age_exemption():
    p = {b"a": row("a").encode(), b"o": row("o", created="2000-01-01T00:00:00").encode()}
    c = {b"a": p[b"a"]}
    assert src.score_index(p, c, set(), set()).lost == [b"o"]
    s = src.score_index(p, c, set(), set(), date(2026, 10, 15))
    assert s.lost == [] and s.sweep_eligible == [b"o"] and not s.fires


def test_counters_equal_or_higher_are_not_backward():
    p = src.parse_rows(jsonl(row("a", count=3, noise=1)).encode())
    assert src.counters_backward(p, src.parse_rows(jsonl(row("a", count=3, noise=1)).encode())) == []
    assert src.counters_backward(p, src.parse_rows(jsonl(row("a", count=9, noise=4)).encode())) == []
    assert src.counters_backward(p, src.parse_rows(jsonl(row("a", count=9, noise=0)).encode())) == [b"a"]


def test_journal_fires_needs_a_past_day_and_more_out_than_in():
    assert src.journal_fires("2026-10-03", "2026-10-15", added=0, removed=1)
    assert not src.journal_fires("2026-10-15", "2026-10-15", added=0, removed=9)
    assert not src.journal_fires("2026-10-03", "2026-10-15", added=2, removed=2)
