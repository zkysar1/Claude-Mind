"""A goal closes when its own work has landed, or when the close says who lands it ().

The uncommitted-work gate finds the commits whose message names the closing goal and that the
branch they must reach does not contain. Until 2026-12-15 any override text waived them, and
iteration-close.sh writes one on every deep close, so a goal could be marked completed while its
result sat in a pull request that no open goal owned. The measured closes:
core/config/rationale/close-needs-a-landing.md.

THE CONTRACT PINNED HERE
  1. No override text, automatic or typed, waives such a commit unless it says who lands it.
     The refused close writes no audit row.
  2. "carried-by: <goal id>" is accepted when that goal is open, its record names this goal or
     the commit, and the commit is on a remote branch; otherwise it is refused with the reason.
     A goal queue that cannot be read never refuses: the answer stands, marked unchecked.
  3. "never-lands: <why>" is accepted with a reason and refused without one.
  4. The same texts waive everything else as before: dirty files, and a commit this goal does
     not own (the arm the g-115-10704 census found noisy).
  5. The audit row says who lands the commits.
  6. The refusal names only what the override did not carry, and offers the exits in order:
     land it, keep the goal open, name the goal that lands it, say it never lands.
  7. dry_run decides the same and writes nothing.
  8. The automatic texts are read from iteration-close.sh, not copied here.
  9. An override covers the files it names (files_named_in), and the daemon's source is
     framework code.
 10. A commit that names the goal counts however old it is; another goal's stops counting
     after the freshness window.
 11. A commit this goal owns that a landed squash lists by subject has landed (g-115-10704):
     the squash-merge shape _landed_by_content's patch tests cannot see (a commit from the
     middle of a branch whose tip is not a candidate). A message that merely contains the
     subject, a landing commit older than the commit, and a landing commit that changes other
     files each leave it armed, and a git error releases nothing.
 12. A commit an earlier close left to this goal is this goal's own, whatever its message
     says: the goal closes when it has landed, or hands it on the same way.
 13. A close refused over an override that does not say who lands the commit is counted
     once in the gate firings; a dry run, a close with no override and an accepted answer
     add nothing to that count.
 14. A commit is the goal's own when its subject line names the goal. One that only lists the
     goal in its body (a squash, a promotion commit) carried other work and is not this goal's.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "gates"))

import gates.uncommitted_work as gate_mod  # noqa: E402
from gates.uncommitted_work import (  # noqa: E402
    _listed_in_landed_squash,
    evaluate,
    files_named_in,
    refusal_body,
)

ITERATION_CLOSE = SCRIPTS / "iteration-close.sh"
GOAL, CARRIER = "g-998-11", "g-999-07"
OWN = f"fix({GOAL}): work on an open branch"


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args],
                       capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"
    return r.stdout.strip()


def _origin_and_clone(tmp_path: Path, name: str) -> Path:
    origin = tmp_path / f"{name}-origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "master", str(origin)],
                   capture_output=True, check=True)
    seed = tmp_path / f"{name}-seed"
    subprocess.run(["git", "init", "-b", "master", str(seed)],
                   capture_output=True, check=True)
    _git(seed, "config", "user.email", "t@t"); _git(seed, "config", "user.name", "t")
    (seed / "app.py").write_text("v1\n")
    _git(seed, "add", "-A"); _git(seed, "commit", "-m", "seed")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "origin", "master")
    clone = tmp_path / name
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)],
                   capture_output=True, check=True)
    _git(clone, "config", "user.email", "t@t"); _git(clone, "config", "user.name", "t")
    return clone


def _world(tmp_path: Path, roots: list[Path]) -> Path:
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    lines = "\n".join(f'  - "{r}"' for r in roots)
    (world / "delivery-repos.yaml").write_text(f"# test manifest\nroots:\n{lines}\n")
    return world


@pytest.fixture
def framework_repo(tmp_path):
    repo = tmp_path / "framework"
    subprocess.run(["git", "init", "-b", "master", str(repo)],
                   capture_output=True, check=True)
    _git(repo, "config", "user.email", "t@t"); _git(repo, "config", "user.name", "t")
    (repo / "README.md").write_text("x\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-m", "seed")
    return repo


def _own_commit_on_a_branch(clone: Path, push: bool = True) -> str:
    """This goal's own work: committed on a feature branch, pushed unless told not to,
    never merged."""
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2 own\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", OWN)
    sha = _git(clone, "rev-parse", "HEAD")
    if push:
        _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "master")
    return sha


def _local_commit_naming_no_goal(clone: Path) -> str:
    """Another goal's unpushed work: it blocks a close with no override, and nobody here owns it."""
    (clone / "other.py").write_text("v2 local\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "an anonymous subject naming no goal")
    return _git(clone, "rev-parse", "HEAD")


def _dirty_framework_file(repo: Path) -> None:
    (repo / "core" / "scripts").mkdir(parents=True)
    (repo / "core" / "scripts" / "foo.py").write_text("x = 1\n")


def _queue(store: Path, *goals: dict) -> None:
    store.mkdir(parents=True, exist_ok=True)
    (store / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-999", "goals": list(goals)}) + "\n", encoding="utf-8")


def _auto_strings() -> dict:
    """The override strings iteration-close.sh writes, keyed by the closer they name."""
    text = ITERATION_CLOSE.read_text(encoding="utf-8")
    found = re.findall(r'AUTO_OVERRIDE_UNCOMMITTED="(auto: [^"]*)"', text)
    by: dict = {}
    for s in found:
        key = ("drained" if "drained close" in s
               else "worker" if "worker Body" in s
               else "iteration-commit" if "iteration-commit" in s else None)
        assert key and key not in by, f"unrecognised or repeated auto string: {s!r}"
        by[key] = s
    assert set(by) == {"drained", "worker", "iteration-commit"}, found
    return by


def _close(framework_repo: Path, world: Path, override, **kw) -> dict:
    return evaluate(goal_id=GOAL, override=override, repo_path=framework_repo,
                    world_dir=world, **kw)


def _own_shas(res: dict) -> list:
    return [c for f in res["own_stranded_repos"] for c in f["stranded_commits"]]


def _rows(world: Path) -> list:
    ledger = world / "uncommitted-work-overrides.jsonl"
    return [json.loads(l) for l in ledger.read_text().splitlines()] if ledger.exists() else []


# ---------------------------------------------------------------------------
# Who lands it: the two answers, and every other text.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "worker", "iteration-commit", "drained",        # the three iteration-close.sh writes
    "PR #7 open, held for its merge turn",
    "guard-4638: the reducer lands what a worker commits",
])
def test_no_text_waives_this_goals_own_commit_unless_it_says_who_lands_it(
        tmp_path, framework_repo, text):
    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    override = _auto_strings().get(text, text)
    res = _close(framework_repo, world, override)
    assert res["would_block"] is True, res["stranded_repos"]
    assert res["override_applied"] is None
    assert res["override_not_accepted"] == override
    assert res["landing_answer"]["problem"] == "it does not say who lands them"
    assert _own_shas(res) == [sha]
    assert _rows(world) == []            # a refused close waived nothing


def test_a_refused_override_is_counted_once_in_the_gate_firings(tmp_path, framework_repo, monkeypatch):
    import _gate_log
    meta = tmp_path / "meta"
    meta.mkdir()
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setattr(_gate_log, "META_DIR", meta)

    def counted() -> list:
        return [ln for f in meta.glob("gate-firings*.jsonl")
                for ln in f.read_text(encoding="utf-8").splitlines() if "own-commit-unlanded" in ln]

    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    text = "PR #7 open, held for its merge turn"
    assert _close(framework_repo, world, None)["would_block"] is True
    assert counted() == []               # no override: the ordinary refusal, counted elsewhere
    assert _close(framework_repo, world, text, dry_run=True)["would_block"] is True
    assert counted() == []               # a dry run writes nothing
    assert _close(framework_repo, world, text)["would_block"] is True
    (row,) = counted()
    assert GOAL in row and sha[:7] in row and "it does not say who lands them" in row
    res = _close(framework_repo, world, "never-lands: the experiment was dropped and its branch goes with it")
    assert res["would_block"] is False and res["landing_answer"]["ok"] is True
    assert len(counted()) == 1           # an accepted answer is not a refusal


@pytest.mark.parametrize("field", ["progress_note", "description"])
def test_an_open_goal_that_names_the_work_carries_it(tmp_path, framework_repo, field):
    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    names_it = {"progress_note": f"merge PR #7 of {GOAL} after its review",
                "description": f"land {sha[:10]}"}[field]
    _queue(world, {"id": CARRIER, "status": "pending", field: names_it})
    res = _close(framework_repo, world, f"PR #7 waits for its review (carried-by: {CARRIER}).")
    assert res["would_block"] is False, res["landing_answer"]
    assert res["override_not_accepted"] is None and res["own_stranded_repos"] == []
    (row,) = _rows(world)
    own = row["own_commits"]
    assert (own["kind"], own["carrier"], own["why"]) == ("carried-by", CARRIER, None)
    assert [c.rsplit(":", 1)[1] for c in own["commits"]] == [sha]
    assert row["would_block_halves"]["stranded"] is True


def test_the_goal_that_took_a_commit_over_cannot_close_without_it(tmp_path, framework_repo):
    """Otherwise carried-by only moves the pile one goal further."""
    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    _queue(world, {"id": CARRIER, "status": "pending", "progress_note": f"merge the PR of {GOAL}"},
           {"id": "g-999-08", "status": "pending", "progress_note": f"land {sha[:10]}"})

    def carrier_closes(override=None):
        return evaluate(goal_id=CARRIER, override=override, repo_path=framework_repo, world_dir=world)

    assert carrier_closes()["would_block"] is False, "nothing was left to it yet"
    assert _close(framework_repo, world, f"carried-by: {CARRIER}")["would_block"] is False
    res = carrier_closes("auto: iteration-commit.sh commits framework changes")
    assert res["would_block"] is True and _own_shas(res) == [sha]
    body = refusal_body(CARRIER, res)
    (commit,) = body["blocking"]["commits"]
    assert commit["left_to_this_goal_by"] == GOAL and commit["names_this_goal"] is False
    assert carrier_closes()["would_block"] is True

    assert carrier_closes("carried-by: g-999-08")["would_block"] is False, "handed on the same way"
    _git(clone, "push", "-q", "origin", f"{sha}:master")
    _git(clone, "fetch", "-q", "origin")
    assert carrier_closes()["would_block"] is False, "it has landed"


def test_a_left_commit_nobody_here_can_see_and_a_torn_ledger_never_refuse(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    world = _world(tmp_path, [clone])
    row = {"goal_id": GOAL, "own_commits": {"kind": "carried-by", "carrier": CARRIER,
                                            "commits": ["/elsewhere/repo:" + "a" * 40]}}
    (world / "uncommitted-work-overrides.jsonl").write_text(
        json.dumps(row) + "\n" + json.dumps(row)[:-9] + "\n", encoding="utf-8")
    res = evaluate(goal_id=CARRIER, override=None, repo_path=framework_repo, world_dir=world)
    assert res["would_block"] is False and res["left_here"] == {"a" * 40: GOAL}


@pytest.mark.parametrize("goals, said, problem", [
    ([], CARRIER, f"no goal {CARRIER} is in the world queue"),
    ([{"id": CARRIER, "status": "completed", "description": GOAL}], CARRIER,
     f"{CARRIER} is completed"),
    ([{"id": CARRIER, "status": "candidate", "description": GOAL}], CARRIER,
     "is candidate, so nobody will land this from it (parked): land it yourself"),
    ([{"id": CARRIER, "status": "pending", "description": "another subject"}], CARRIER,
     f"{CARRIER} names neither {GOAL} nor the commit"),
    ([{"id": GOAL, "status": "in-progress"}], GOAL, "is the goal being closed"),
    ([{"id": CARRIER, "status": "pending", "description": GOAL}], "the-next-one",
     "is not a goal id"),
], ids=["unknown", "closed", "parked", "does-not-name-it", "itself", "not-an-id"])
def test_a_goal_that_cannot_land_it_is_refused_with_the_reason(
        tmp_path, framework_repo, goals, said, problem):
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    _queue(world, *goals)
    res = _close(framework_repo, world, f"carried-by: {said}")
    assert res["would_block"] is True
    assert problem in res["landing_answer"]["problem"]
    assert problem in refusal_body(GOAL, res)["remedy"][0]
    assert _rows(world) == []


@pytest.mark.parametrize("names", [
    f"{GOAL}8",                  # a longer id that starts with this one ( for )
    f"{GOAL}-a",                 # a suffix id is another goal
    f"x{GOAL}",
], ids=["longer-id", "suffix-id", "prefixed"])
def test_a_carrier_that_names_only_a_longer_id_does_not_carry_it(
        tmp_path, framework_repo, names):
    """The record must name this goal, not a different id that contains it (research PR 738)."""
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    _queue(world, {"id": CARRIER, "status": "pending", "progress_note": f"merge the PR of {names}"})
    res = _close(framework_repo, world, f"carried-by: {CARRIER}")
    assert res["would_block"] is True, res["landing_answer"]
    assert "names neither" in res["landing_answer"]["problem"]
    _queue(world, {"id": CARRIER, "status": "pending",
                   "progress_note": f"merge the PR of {names} and of {GOAL}."})
    assert _close(framework_repo, world, f"carried-by: {CARRIER}")["would_block"] is False


@pytest.mark.parametrize("note", [f"merge this:\n{GOAL} lands with it", f"next:\t{GOAL}",
                                  "land it:\n{sha7}"], ids=["id-starts-a-line", "id-after-tab",
                                                             "commit-starts-a-line"])
def test_a_carrier_that_names_it_at_the_start_of_a_line_carries_it(tmp_path, framework_repo, note):
    """The record is read as written: as JSON a line break reads as the letter n, so an id
    or a commit that started a line used to count as part of a longer word (PR 64 review)."""
    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    _queue(world, {"id": CARRIER, "status": "pending", "progress_note": note.format(sha7=sha[:7])})
    res = _close(framework_repo, world, f"carried-by: {CARRIER}")
    assert res["would_block"] is False, res["landing_answer"]


def test_a_carrier_must_name_the_commit_not_a_hex_run_that_contains_it(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    other = "0" * 33 + sha[:7]      # another 40-hex sha whose tail holds this one's prefix
    _queue(world, {"id": CARRIER, "status": "pending", "description": f"land {other}"})
    assert _close(framework_repo, world, f"carried-by: {CARRIER}")["would_block"] is True
    _queue(world, {"id": CARRIER, "status": "pending", "description": f"land {sha[:7].upper()}"})
    assert _close(framework_repo, world, f"carried-by: {CARRIER}")["would_block"] is False


def test_a_torn_line_does_not_hide_the_carriers_readable_record(tmp_path, framework_repo):
    """A torn line naming the carrier used to end the read, so the close passed unchecked
    even when the carrier's own record, further on, refuses it."""
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    good = json.dumps({"id": "asp-999", "goals": [
        {"id": CARRIER, "status": "completed", "description": GOAL}]})
    (world / "aspirations.jsonl").write_text(
        '{"torn": ["' + CARRIER + '"\n' + good + "\n", encoding="utf-8")
    res = _close(framework_repo, world, f"carried-by: {CARRIER}")
    assert res["would_block"] is True, res["landing_answer"]
    assert f"{CARRIER} is completed" in res["landing_answer"]["problem"]


def test_another_goal_cannot_carry_a_commit_that_is_only_on_this_disk(tmp_path, framework_repo):
    """Whoever takes the carrier works on another box, where an unpushed commit does not exist."""
    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone, push=False)
    world = _world(tmp_path, [clone])
    _queue(world, {"id": CARRIER, "status": "pending", "description": GOAL})
    res = _close(framework_repo, world, f"carried-by: {CARRIER}")
    assert res["would_block"] is True
    assert sha[:10] in res["landing_answer"]["problem"]
    assert "push its branch first" in res["landing_answer"]["problem"]
    _git(clone, "push", "-q", "-u", "origin", "feature")
    assert _close(framework_repo, world, f"carried-by: {CARRIER}")["would_block"] is False


def test_a_carrier_in_the_closing_agents_own_queue_counts(tmp_path, framework_repo, monkeypatch):
    import _paths
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    _queue(world)                                    # readable, and it does not hold the carrier
    _queue(tmp_path / "agent", {"id": CARRIER, "status": "in-progress", "description": GOAL})
    monkeypatch.setattr(_paths, "agent_dir", lambda name: tmp_path / "agent")
    text = f"carried-by: {CARRIER}"
    assert _close(framework_repo, world, text)["would_block"] is True
    assert _close(framework_repo, world, text, agent_name="tester")["would_block"] is False


@pytest.mark.parametrize("queue", [None, '{"torn": ["' + CARRIER + '"'], ids=["absent", "torn"])
def test_a_queue_that_cannot_be_read_never_refuses(tmp_path, framework_repo, queue):
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    if queue is not None:
        (world / "aspirations.jsonl").write_text(queue + "\n", encoding="utf-8")
    res = _close(framework_repo, world, f"carried-by: {CARRIER}")
    assert res["would_block"] is False, res["landing_answer"]
    assert _rows(world)[-1]["own_commits"]["why"].startswith("carrier NOT checked")


@pytest.mark.parametrize("text, accepted", [
    ("never-lands: replaced by PR #9 of the same goal", True),
    ("never-lands:", False),
    ("never-lands: no", False),
    ("never-lands: <why, copied from the refusal>", False),
])
def test_never_lands_needs_a_reason(tmp_path, framework_repo, text, accepted):
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    res = _close(framework_repo, world, text)
    assert res["would_block"] is not accepted
    if accepted:
        own = _rows(world)[-1]["own_commits"]
        assert (own["kind"], own["why"]) == ("never-lands", "replaced by PR #9 of the same goal")
    else:
        assert _rows(world) == []


# ---------------------------------------------------------------------------
# Everything else is waived as before, and the refusal names only what is left.
# ---------------------------------------------------------------------------
def test_an_override_still_passes_dirty_framework_files(tmp_path, framework_repo):
    _dirty_framework_file(framework_repo)
    world = tmp_path / "world"
    world.mkdir()
    bare = _close(framework_repo, world, None)
    assert bare["dirty_framework_files"] == ["core/scripts/foo.py"]   # the premise
    assert bare["would_block"] is True
    res = _close(framework_repo, world, _auto_strings()["worker"])
    assert res["would_block"] is False
    assert res["override_not_accepted"] is None and res["landing_answer"] is None
    row = _rows(world)[-1]
    assert row["would_block_halves"]["dirty"] is True and "own_commits" not in row


@pytest.mark.parametrize("carried", [True, False], ids=["valid-carrier", "no-carrier"])
def test_a_falsified_claim_still_says_whether_the_commits_were_answered(
        tmp_path, framework_repo, monkeypatch, carried):
    """complete-by reads only own_stranded_repos. The refusal for a falsified claim about
    the dirty files used to return before working that out, so complete-by closed the goal
    with its carrier never checked (fleet review of PR 64)."""
    _dirty_framework_file(framework_repo)
    clone = _origin_and_clone(tmp_path, "product")
    sha = _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    _queue(world, *([{"id": CARRIER, "status": "pending", "progress_note": f"lands {GOAL}"}]
                    if carried else []))
    monkeypatch.setattr(gate_mod, "_check_override_evidence",
                        lambda *a, **k: {"falsified": True, "checked": True, "evidence": ["e"]})
    res = _close(framework_repo, world,
                 f"carried-by: {CARRIER}; the dirty files are another session's")
    assert res["override_refused"] is True and res["would_block"] is True   # the premise
    assert _own_shas(res) == ([] if carried else [sha])


def test_an_override_still_waives_a_stranded_commit_this_goal_does_not_own(
        tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    sha = _local_commit_naming_no_goal(clone)
    world = _world(tmp_path, [clone])
    assert _close(framework_repo, world, None)["stranded_would_block"] is True   # the premise
    res = _close(framework_repo, world, _auto_strings()["worker"])
    assert res["would_block"] is False
    assert res["own_stranded_repos"] == []
    row = _rows(world)[-1]
    assert row["would_block_halves"]["stranded"] is True
    assert any(b.endswith(sha) for b in row["blocking_commits"]), row


def test_one_text_can_answer_for_the_commit_and_waive_the_rest(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    _dirty_framework_file(framework_repo)
    world = _world(tmp_path, [clone])
    _queue(world, {"id": CARRIER, "status": "pending", "description": GOAL})
    res = _close(framework_repo, world,
                 f"core/scripts/foo.py is an earlier leftover; carried-by: {CARRIER}")
    assert res["would_block"] is False, res["landing_answer"]
    row = _rows(world)[-1]
    assert row["would_block_halves"]["dirty"] is True
    assert row["would_block_halves"]["stranded"] is True
    assert row["own_commits"]["carrier"] == CARRIER


def test_the_refusal_names_only_what_the_override_did_not_carry(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    own = _own_commit_on_a_branch(clone)
    _local_commit_naming_no_goal(clone)
    _dirty_framework_file(framework_repo)
    world = _world(tmp_path, [clone])
    res = _close(framework_repo, world, _auto_strings()["worker"])
    assert res["would_block"] is True
    body = refusal_body(GOAL, res)
    assert set(body["blocking"]) == {"commits"}, body["blocking"]
    assert [c["sha"] for c in body["blocking"]["commits"]] == [own[:10]]
    assert body["not_blocking"]["carried_by_the_override"] == {
        "dirty_framework_files": 1, "other_stranded_commits": 1,
        "dirty_tracked_files": 0}
    assert "own_stranded_repos" not in body["gate_output"]
    assert body["remedy"][0].startswith("The override was not accepted")


def test_with_no_override_the_refusal_offers_the_exits_in_order(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    body = refusal_body(GOAL, _close(framework_repo, world, None))
    (commit,) = body["blocking"]["commits"]
    assert (commit["names_this_goal"], commit["pushed"]) == (True, True)
    text = "\n".join(body["remedy"])
    at = [text.index(s) for s in ("Merge the PR", "keep it open", "carried-by:", "never-lands:")]
    assert at == sorted(at), text
    assert "never on the merge itself" in text
    assert "already reached the branch another way" in text    # the exit for a squash the gate cannot match
    assert "was not accepted" not in text
    assert "For another goal's commit" not in text      # there is none here


def test_a_dry_run_decides_the_same_and_writes_nothing(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    _own_commit_on_a_branch(clone)
    world = _world(tmp_path, [clone])
    _queue(world, {"id": CARRIER, "status": "pending", "description": GOAL})
    for text, blocked in ((f"carried-by: {CARRIER}", False), ("PR #7 open", True)):
        assert _close(framework_repo, world, text, dry_run=True)["would_block"] is blocked
    assert _rows(world) == []
    _close(framework_repo, world, f"carried-by: {CARRIER}")
    assert len(_rows(world)) == 1                       # the control: a real close writes it


# ---------------------------------------------------------------------------
# An override covers the files it names.
# ---------------------------------------------------------------------------
FILES = ["core/scripts/foo.py", "core/scripts/tests/test_foo.py",
         ".claude/skills/a/SKILL.md", ".claude/skills/b/SKILL.md"]


@pytest.mark.parametrize("text, named", [
    ("core/scripts/foo.py is an earlier leftover", {FILES[0]}),
    ("foo.py is an earlier leftover", {FILES[0]}),
    ("foo.py.", {FILES[0]}),
    ("scripts/foo.py and tests/test_foo.py", {FILES[0], FILES[1]}),
    (r"core\scripts\foo.py", {FILES[0]}),
    ("a/SKILL.md is not mine", {FILES[2]}),
    ("SKILL.md is not mine", set()),                          # two files share that name
    ("my-foo.py, foo.pyc, foo.py.bak, x/foo.py", set()),      # other files
    ("the files of an earlier goal", set()),
    ("", set()),
    (None, set()),
])
def test_files_named_in_reads_a_path_its_last_two_parts_or_a_unique_name(text, named):
    assert files_named_in(text, FILES) == named


@pytest.mark.parametrize("path, counted", [
    ("mind_api/src/endpoints/hooks.py", True),
    ("mind_api/tests/test_hooks.py", True),
    ("mind_api/state/daemon.json", False),
    ("mind_api/docs/notes.md", False),
])
def test_the_daemons_source_is_framework_code(path, counted):
    assert gate_mod._is_framework_code(path) is counted


# ---------------------------------------------------------------------------
# A commit a landed squash lists by subject has landed.
# ---------------------------------------------------------------------------
SECOND = "feat: the second part, filed under another goal"
SQUASH_TITLE = "feat: the whole branch as one commit (#12)"


def _commit(clone: Path, path: str, content: str, message: str, when: str = "") -> str:
    """One commit on the checked-out branch; when (ISO 8601) sets both dates."""
    (clone / path).write_text(content)
    _git(clone, "add", "-A")
    env = dict(os.environ)
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    r = subprocess.run(["git", "-C", str(clone), "commit", "-q", "-m", message],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return _git(clone, "rev-parse", "HEAD")


def _branch_of_two(clone: Path, *own: str) -> list:
    """A pushed, unmerged branch: one commit per subject in own (each names the
    goal), then a tip that names no goal. All edit app.py, so no own commit's
    content is on the default branch once only the final state lands, and the
    tip is not a candidate: the shape the real refusal had."""
    _git(clone, "checkout", "-q", "-b", "feature")
    shas = [_commit(clone, "app.py", f"v{i + 2}\n", s)
            for i, s in enumerate(own or (OWN,))]
    _commit(clone, "app.py", "final\n", SECOND)
    _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "master")
    return shas


def _land(clone: Path, message: str, path: str = "app.py", when: str = "") -> str:
    """A commit on the default branch under a NEW sha, as a squash merge leaves it."""
    sha = _commit(clone, path, "final\n", message, when)
    _git(clone, "push", "-q", "origin", "master")
    return sha


def _listing(*subjects: str) -> str:
    """A squash message as the hosting service writes it: a title, then each
    commit of the branch as a bullet."""
    return SQUASH_TITLE + "\n\n" + "".join(f"* {s}\n" for s in subjects)


def test_a_commit_a_landed_squash_lists_has_landed(tmp_path, framework_repo, capsys):
    clone = _origin_and_clone(tmp_path, "product")
    (first,) = _branch_of_two(clone)
    squash = _land(clone, _listing(OWN, SECOND))
    world = _world(tmp_path, [clone])
    # The premise: the patch tests cannot see this squash.
    assert gate_mod._landed_by_content(clone, "origin/master", [first]) == {}
    res = evaluate(goal_id=GOAL, override=None, repo_path=framework_repo, world_dir=world)
    (finding,) = res["stranded_repos"]
    assert finding["landed_stranded_commits"] == [first]
    assert finding["landed_via"] == {first: f"listed by {squash[:10]}"}
    assert finding["stranded_attributed_commits"] == [] and res["own_stranded_repos"] == []
    assert f"listed by {squash[:10]}" in capsys.readouterr().err      # released, and reported


def test_an_old_commit_that_names_the_goal_still_counts(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    old = _commit(clone, "app.py", "v2\n", OWN, when="2026-01-05T00:00:00")
    _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "-b", "local", "master")
    other = _commit(clone, "other.py", "v2\n", "another goal's unpushed work",
                    when="2026-01-05T00:00:00")
    _git(clone, "checkout", "-q", "master")
    world = _world(tmp_path, [clone])
    res = _close(framework_repo, world, _auto_strings()["worker"])
    assert res["would_block"] is True and _own_shas(res) == [old]
    (finding,) = res["stranded_repos"]
    assert finding["stranded_commits"] == [old]               # never the other goal's
    assert finding["stale_stranded_commits"] == [other]       # which is still reported


def test_a_commit_that_only_lists_the_goal_in_its_body_is_not_the_goals_own(tmp_path, framework_repo):
    """A squash lists the subjects of what it carried: a promotion commit names hundreds of goals
    in its body, sits on the production branch and never reaches the landing ref. It is seen,
    and it is not this goal's work; the goal's real commit beside it still is."""
    clone = _origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "production")
    (clone / "promoted.py").write_text("v1\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m",
         f"promote: dev to main (2 commit(s))\n\n* {OWN} (#7)\n\n* fix(g-998-12): another goal")
    listed = _git(clone, "rev-parse", "HEAD")
    _git(clone, "push", "-q", "-u", "origin", "production")
    _git(clone, "checkout", "-q", "master")
    world = _world(tmp_path, [clone])
    res = _close(framework_repo, world, _auto_strings()["iteration-commit"], dry_run=True)
    assert res["would_block"] is False and _own_shas(res) == [], res
    seen = [c for f in res["stranded_repos"] for c in f.get("unattributed_unmerged") or []]
    assert seen == [listed], "the scan must have read the commit, or this proves nothing"
    own = _own_commit_on_a_branch(clone)
    res = _close(framework_repo, world, _auto_strings()["iteration-commit"], dry_run=True)
    assert res["would_block"] is True and _own_shas(res) == [own]


def test_the_listing_releases_each_commit_on_its_own(tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    _branch_of_two(clone)
    _land(clone, _listing(OWN, SECOND))
    _git(clone, "checkout", "-q", "-b", "feature-2")
    unlisted = _commit(clone, "other2.py", "x\n",
                       f"fix({GOAL}): a second branch of this goal, never merged")
    _git(clone, "push", "-q", "-u", "origin", "feature-2")
    _git(clone, "checkout", "-q", "master")
    world = _world(tmp_path, [clone])
    res = evaluate(goal_id=GOAL, override=_auto_strings()["worker"],
                   repo_path=framework_repo, world_dir=world)
    assert res["would_block"] is True
    assert [c for f in res["own_stranded_repos"] for c in f["stranded_commits"]] == [unlisted]
    body = refusal_body(GOAL, res)
    assert [c["sha"] for c in body["blocking"]["commits"]] == [unlisted[:10]]


def test_a_landing_commit_older_than_the_candidate_does_not_release_it(
        tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    (first,) = _branch_of_two(clone)
    _land(clone, _listing(OWN, SECOND), when="2020-01-01T00:00:00")
    world = _world(tmp_path, [clone])
    res = evaluate(goal_id=GOAL, override=_auto_strings()["worker"],
                   repo_path=framework_repo, world_dir=world)
    assert res["would_block"] is True
    assert res["stranded_repos"][0]["landed_stranded_commits"] == []
    assert [c for f in res["own_stranded_repos"] for c in f["stranded_commits"]] == [first]


def test_a_landing_commit_that_changes_other_files_does_not_release_it(
        tmp_path, framework_repo):
    clone = _origin_and_clone(tmp_path, "product")
    (first,) = _branch_of_two(clone)
    _land(clone, _listing(OWN, SECOND), path="other.txt")
    world = _world(tmp_path, [clone])
    res = evaluate(goal_id=GOAL, override=_auto_strings()["worker"],
                   repo_path=framework_repo, world_dir=world)
    assert res["would_block"] is True
    assert [c for f in res["own_stranded_repos"] for c in f["stranded_commits"]] == [first]


@pytest.mark.parametrize("message", [
    f'Revert "{OWN}"\n\nThis reverts commit 0123abc.\n',
    f"feat: an unrelated change\n\nSee {OWN} for the background.\n",
    f"feat: an unrelated change\n\n* {OWN} and more\n",
], ids=["revert-title", "prose-mention", "longer-line"])
def test_a_message_that_only_contains_the_subject_does_not_release_it(
        tmp_path, framework_repo, message):
    clone = _origin_and_clone(tmp_path, "product")
    (first,) = _branch_of_two(clone)
    _land(clone, message)
    world = _world(tmp_path, [clone])
    res = evaluate(goal_id=GOAL, override=_auto_strings()["worker"],
                   repo_path=framework_repo, world_dir=world)
    assert res["would_block"] is True
    assert [c for f in res["own_stranded_repos"] for c in f["stranded_commits"]] == [first]


def test_a_one_commit_squash_title_form_releases_the_commit(tmp_path):
    clone = _origin_and_clone(tmp_path, "product")
    (first,) = _branch_of_two(clone)
    squash = _land(clone, f"{OWN} (#12)\n")
    assert _listed_in_landed_squash(clone, "origin/master", [first]) == {first: squash}


def test_an_unreadable_ref_or_commit_releases_nothing(tmp_path):
    clone = _origin_and_clone(tmp_path, "product")
    (first,) = _branch_of_two(clone)
    squash = _land(clone, _listing(OWN, SECOND))
    assert _listed_in_landed_squash(clone, "origin/master", [first]) == {first: squash}
    assert _listed_in_landed_squash(clone, "origin/no-such-ref", [first]) == {}
    assert _listed_in_landed_squash(clone, "origin/master", ["0" * 40]) == {}
    assert _listed_in_landed_squash(clone, "origin/master", []) == {}


def test_a_candidate_past_the_probe_cap_stays_armed(tmp_path, monkeypatch):
    clone = _origin_and_clone(tmp_path, "product")
    second_own = f"fix({GOAL}): the second own commit"
    first, second = _branch_of_two(clone, OWN, second_own)
    squash = _land(clone, _listing(OWN, second_own, SECOND))
    both = _listed_in_landed_squash(clone, "origin/master", [first, second])
    assert both == {first: squash, second: squash}
    monkeypatch.setattr(gate_mod, "_LANDED_PROBE_CAP", 1)
    assert _listed_in_landed_squash(clone, "origin/master", [first, second]) == {first: squash}


def test_a_hit_past_the_match_cap_stays_unread(tmp_path, monkeypatch):
    clone = _origin_and_clone(tmp_path, "product")
    (first,) = _branch_of_two(clone)
    squash = _land(clone, _listing(OWN, SECOND))
    _land(clone, _listing(OWN), path="other.txt")     # the newest hit; it cannot release
    assert _listed_in_landed_squash(clone, "origin/master", [first]) == {first: squash}
    monkeypatch.setattr(gate_mod, "_SQUASH_LIST_MATCH_CAP", 1)
    assert _listed_in_landed_squash(clone, "origin/master", [first]) == {}


def test_a_finding_built_without_the_own_commit_key_still_evaluates(
        tmp_path, framework_repo, monkeypatch):
    """Findings are also built by hand (stubs, an older producer), so evaluate() reads
    stranded_attributed_commits defensively."""
    legacy = {"repo": "r", "default_ref": "origin/master", "dirty_tracked": [],
              "stale_dirty_tracked": [], "stranded_commits": [],
              "stale_stranded_commits": [], "unattributed_unmerged": [],
              "content_free_stranded_commits": [], "landed_stranded_commits": [],
              "landed_via": {}}
    monkeypatch.setattr(gate_mod, "get_stranded_repos", lambda *a, **k: [legacy])
    world = tmp_path / "world"
    world.mkdir()
    res = evaluate(goal_id=GOAL, override=_auto_strings()["worker"],
                   repo_path=framework_repo, world_dir=world)
    assert res["would_block"] is False


def test_an_empty_commit_is_never_released(tmp_path):
    clone = _origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    r = subprocess.run(["git", "-C", str(clone), "commit", "-q", "--allow-empty",
                        "-m", OWN], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    empty = _git(clone, "rev-parse", "HEAD")
    _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "master")
    _land(clone, _listing(OWN))
    # An empty path set is a subset of every path set: without its own guard the
    # path condition would pass for a commit that changed nothing.
    assert _listed_in_landed_squash(clone, "origin/master", [empty]) == {}
